#!/usr/bin/env python3
"""M3 论文全量正式实验驱动（支持 100 任务清单、5 臂消融、3 配对种子、LCOV 解析、断点续跑与安全并发）。

并发策略：
- LLM 规划/实例化 + Anvil 回放阶段（I/O 为主、独立 Anvil 端口）支持多线程并行；
- Echidna 评测阶段通过进程内锁串行执行，避免 crytic-export 竞态并保证墙钟时间（TTFB）测量公平无 CPU 争抢。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from pathlib import Path
from typing import Any

# Ensure local Anvil JSON-RPC never routes through system HTTP proxy
for _k in ("NO_PROXY", "no_proxy"):
    _cur = os.environ.get(_k, "")
    _parts = [p for p in _cur.split(",") if p]
    for _h in ("127.0.0.1", "localhost"):
        if _h not in _parts:
            _parts.append(_h)
    os.environ[_k] = ",".join(_parts)

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / ".tools/phase43-runtime-py311"),
    str(ROOT / "deepseek"),
    str(ROOT / "deepseek/实验过程"),
    str(ROOT / "func/功能"),
]

from AgentA import generate_candidates
from AgentB import SENDERS
from deepseek接口 import CallBudget
from 属性种子上下文 import PROJECTS, load_project_context
from 种子验证 import (
    AnvilSession,
    inspect_initial_state,
    new_seed_id,
    run_echidna,
    write_corpus,
)
from 双阶段执行反馈闭环 import (
    _api_summary,
    _build_escalation_feedback,
    _build_feasibility_feedback,
    _candidate_score,
    _evaluate_candidate_with_repairs,
)

DEFAULT_MANIFEST = (
    ROOT
    / "func/测试过程/SCFuzzBench公开项目接入/结果/M2Plus大规模基准集/dataset_manifest_100.json"
)
DEFAULT_OUT_DIR = ROOT / "deepseek/结果/M3论文正式实验"
DEFAULT_SEEDS = [20261201, 20261202, 20261203]

ECHIDNA_LOCK = threading.Lock()
PRINT_LOCK = threading.Lock()


def _log(msg: str) -> None:
    with PRINT_LOCK:
        print(msg, flush=True)


def _safe_task_dirname(task: dict[str, Any]) -> str:
    gid = task.get("global_task_id", "T000")
    proj = task["project"]
    prop = task["property_name"]
    short_prop = prop[:36]
    return f"{gid}_{proj}_{short_prop}"


def _parse_lcov_metrics(corpus_dir: Path) -> dict[str, Any]:
    """解析 Echidna 输出的最新 covered.*.lcov，并清理体积较大的 .html 文件。"""
    for html_file in corpus_dir.glob("covered.*.html"):
        try:
            html_file.unlink()
        except OSError:
            pass
    lcov_files = sorted(corpus_dir.glob("covered.*.lcov"), key=lambda p: p.stat().st_mtime)
    if not lcov_files:
        return {
            "lcov_file": None,
            "lcov_lines_found": None,
            "lcov_lines_hit": None,
            "lcov_line_coverage_pct": None,
            "lcov_branches_found": None,
            "lcov_branches_hit": None,
        }
    latest = lcov_files[-1]
    lf_total = 0
    lh_total = 0
    da_total = 0
    da_hit = 0
    brf_total = 0
    brh_total = 0
    try:
        for line in latest.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("LF:"):
                lf_total += int(line[3:].strip() or 0)
            elif line.startswith("LH:"):
                lh_total += int(line[3:].strip() or 0)
            elif line.startswith("DA:"):
                parts = line[3:].strip().split(",")
                if len(parts) >= 2:
                    da_total += 1
                    if int(parts[1].strip() or 0) > 0:
                        da_hit += 1
            elif line.startswith("BRF:"):
                brf_total += int(line[4:].strip() or 0)
            elif line.startswith("BRH:"):
                brh_total += int(line[4:].strip() or 0)
    except Exception:
        return {
            "lcov_file": latest.name,
            "lcov_lines_found": None,
            "lcov_lines_hit": None,
            "lcov_line_coverage_pct": None,
            "lcov_branches_found": None,
            "lcov_branches_hit": None,
        }
    lines_found = lf_total if lf_total > 0 else da_total
    lines_hit = lh_total if lf_total > 0 else da_hit
    pct = round(100.0 * lines_hit / lines_found, 2) if lines_found > 0 else 0.0
    return {
        "lcov_file": latest.name,
        "lcov_lines_found": lines_found,
        "lcov_lines_hit": lines_hit,
        "lcov_line_coverage_pct": pct,
        "lcov_branches_found": brf_total,
        "lcov_branches_hit": brh_total,
    }


def _arm_hyperparams(arm: str, api_log: Path, token_budget: int) -> dict[str, Any]:
    if arm == "oneshot":
        call_options = {
            "model": "deepseek-flash",
            "thinking": "disabled",
            "max_tokens": 4096,
            "max_retries": 1,
            "timeout": 120,
            "budget": CallBudget(token_budget),
            "log_path": api_log,
        }
        return {
            "call_options": call_options,
            "agent_b_init_options": call_options,
            "goal_mode": "default",
            "init_candidates": 1,
            "enable_layer1": False,
            "agent_b_repairs": 0,
            "stage1_replans": 0,
            "stage2_escalations": 0,
            "max_kept_seeds": 1,
        }
    if arm in {"stage1_only", "no_layer1", "hybrid"}:
        shared_budget = CallBudget(max(token_budget, 400_000))
        call_options = {
            "model": "deepseek-flash",
            "thinking": "enabled",
            "max_tokens": 24576,
            "max_retries": 2,
            "timeout": 180,
            "budget": shared_budget,
            "log_path": api_log,
        }
        agent_b_init_options = {
            "model": "deepseek-flash",
            "thinking": "disabled",
            "max_tokens": 4096,
            "max_retries": 2,
            "timeout": 120,
            "budget": shared_budget,
            "log_path": api_log,
        }
        return {
            "call_options": call_options,
            "agent_b_init_options": agent_b_init_options,
            "goal_mode": "falsify",
            "init_candidates": 2,
            "enable_layer1": arm != "no_layer1",
            "agent_b_repairs": 1,
            "stage1_replans": 2,
            "stage2_escalations": 0 if arm == "stage1_only" else 2,
            "max_kept_seeds": 5,
        }
    raise ValueError(f"Unsupported arm: {arm}")


def _synthesize_seeds(
    task: dict[str, Any],
    arm: str,
    arm_root: Path,
    *,
    max_steps: int,
    token_budget: int,
) -> dict[str, Any]:
    """执行（或从断点恢复）单个 (task, arm) 的种子合成与 Anvil 验证阶段。"""
    seed_gen_path = arm_root / "seed_gen_result.json"
    if seed_gen_path.is_file():
        cached = json.loads(seed_gen_path.read_text(encoding="utf-8"))
        if cached.get("completed"):
            return cached

    project = task["project"]
    property_id = task["property_id"]
    property_name = task["property_name"]
    arm_root.mkdir(parents=True, exist_ok=True)
    seed_bank_dir = arm_root / "seed_bank"
    if seed_bank_dir.exists():
        shutil.rmtree(seed_bank_dir)
    api_log = arm_root / "API调用.jsonl"
    if api_log.exists():
        api_log.unlink()

    full_context = load_project_context(project, [property_id])
    prop_context = full_context["properties"][0]
    project_config = PROJECTS[project]
    deployment = project_config.get("deployment", {})
    execution = project_config.get("execution", {})
    runtime = {
        "chain_id": execution.get("chain_id", 1),
        "initial_timestamp": execution.get("deployment_timestamp", 1524785992),
        "initial_block_number": execution.get("deployment_block_number", 4370000),
        "evm_revision": execution.get("hardfork", "shanghai"),
        "harness_address": deployment.get(
            "contract_address",
            execution.get("contract_address", "0xA647ff3c36cFab592509E13860ab8c4F28781a66"),
        ),
        "property_sender": project_config.get("property", {}).get(
            "sender", "0x0000000000000000000000000000000000010000"
        ),
        "gas_price_wei": execution.get("gas_price", 0),
        "gas_limit_per_transaction": execution.get("max_transaction_gas", 12500000),
    }

    hp = _arm_hyperparams(arm, api_log, token_budget)
    call_options = hp["call_options"]
    agent_b_init_options = hp["agent_b_init_options"]
    goal_mode = hp["goal_mode"]
    init_candidates = hp["init_candidates"]
    enable_layer1 = hp["enable_layer1"]
    agent_b_repairs = hp["agent_b_repairs"]
    stage1_replans = hp["stage1_replans"]
    stage2_escalations = hp["stage2_escalations"]
    max_kept_seeds = hp["max_kept_seeds"]

    seed_gen_started = time.monotonic()
    valid_seeds: list[dict[str, Any]] = []
    seen_tx_fingerprints: set[str] = set()
    all_eval_logs: list[dict[str, Any]] = []
    counterexample_found = False
    stage1_replan_used = 0
    stage2_escalation_used = 0
    layer1_repair_total = 0
    sender_pool: list[str] = list(project_config.get("senders") or SENDERS)

    with AnvilSession(project=project) as session:
        init_state = inspect_initial_state(project, prop_context, session=session)
        role_senders = [item["address"] for item in init_state.get("role_addresses", [])]
        sender_pool = list(dict.fromkeys([*(project_config.get("senders") or SENDERS), *role_senders]))
        for address in role_senders:
            session.rpc("anvil_setBalance", [address, hex(100 * 10**18)])
        context = {
            **full_context,
            "deployment_state": init_state,
            "sender_pool": sender_pool,
            "agent_environment": runtime,
        }

        def record_eval(ev: dict[str, Any], phase_tag: str) -> None:
            nonlocal counterexample_found, layer1_repair_total
            layer1_repair_total += len(ev.get("layer1_repairs") or [])
            summary_row = {
                "phase": phase_tag,
                "candidate_id": ev["candidate"].get("candidate_id"),
                "steps": [s.get("function") for s in ev["candidate"].get("steps", [])],
                "status": ev["status"],
                "layer1_repairs": len(ev.get("layer1_repairs") or []),
                "layer2_b_repairs": ev.get("layer2_b_repairs", 0),
                "target_property_violation": bool((ev.get("replay") or {}).get("target_property_violation")),
                "error": ev.get("error"),
            }
            all_eval_logs.append(summary_row)
            if ev["status"] == "executable" and ev.get("replay"):
                fp = json.dumps(ev["replay"].get("resolved_transactions", []), sort_keys=True)
                if fp not in seen_tx_fingerprints:
                    seen_tx_fingerprints.add(fp)
                    valid_seeds.append({**ev, "phase": phase_tag})
                if ev["replay"].get("target_property_violation"):
                    counterexample_found = True

        # Initial Planning (with 1 empty-plan retry)
        planned_list = []
        plan_fb = None
        for plan_try in range(2):
            try:
                plan, _ = generate_candidates(
                    context,
                    max_candidates=init_candidates,
                    max_steps=max_steps,
                    min_steps=1,
                    use_shared_prefixes=False,
                    goal_mode=goal_mode,
                    repair_feedback=plan_fb,
                    tag=f"AgentA_{task['global_task_id']}_{project}_{arm}_init{plan_try + 1}",
                    call_options=call_options,
                )
                planned_list = [r for r in plan.get("property_sequences", []) if r.get("property_id") == property_id]
                if planned_list:
                    break
                plan_fb = (
                    "上次返回的 steps 为空或未通过校验（invalid_records="
                    + json.dumps(plan.get("invalid_records", []), ensure_ascii=False)[:800]
                    + "）。请务必输出至少 1 条包含 1 到 "
                    + str(max_steps)
                    + " 个合法 candidate_actions 步骤的非空序列。"
                )
            except Exception as exc:
                all_eval_logs.append({"phase": f"init_plan_error_{plan_try + 1}", "error": str(exc)[:600]})
                plan_fb = f"上次规划调用失败：{str(exc)[:400]}。请精简输出合法 JSON 序列。"

        failed_evals: list[dict[str, Any]] = []
        for idx, raw_cand in enumerate(planned_list, start=1):
            raw_cand = {**raw_cand, "candidate_id": f"{arm}-init-{idx:02d}"}
            ev = _evaluate_candidate_with_repairs(
                project,
                context,
                prop_context,
                init_state,
                raw_cand,
                session,
                call_options=call_options,
                agent_b_init_options=agent_b_init_options,
                goal_mode=goal_mode,
                enable_layer1=enable_layer1,
                agent_b_repairs=agent_b_repairs,
            )
            record_eval(ev, "initial")
            if ev["status"] != "executable":
                failed_evals.append(ev)
            if counterexample_found:
                break

        # Stage 1 Layer 2: Execution-Feedback Replanning for failed candidates
        while not counterexample_found and not valid_seeds and failed_evals and stage1_replan_used < stage1_replans:
            stage1_replan_used += 1
            ref_fail = failed_evals[-1]
            if ref_fail.get("replay") and ref_fail.get("concrete"):
                _, fb_text = _build_feasibility_feedback(ref_fail["replay"], ref_fail["concrete"], prop_context, init_state)
            else:
                fb_text = f"上次候选生成失败：{ref_fail.get('error')}。请给出简洁合法的多交易计划。"
            try:
                replan, _ = generate_candidates(
                    context,
                    max_candidates=2,
                    max_steps=max_steps,
                    min_steps=1,
                    use_shared_prefixes=False,
                    goal_mode=goal_mode,
                    repair_feedback=fb_text,
                    tag=f"AgentA_{task['global_task_id']}_{project}_{arm}_s1replan{stage1_replan_used}",
                    call_options=call_options,
                )
                new_cands = [r for r in replan.get("property_sequences", []) if r.get("property_id") == property_id]
            except Exception as exc:
                all_eval_logs.append({"phase": f"s1_replan{stage1_replan_used}_error", "error": str(exc)[:600]})
                break
            failed_evals = []
            for idx, raw_cand in enumerate(new_cands, start=1):
                raw_cand = {**raw_cand, "candidate_id": f"{arm}-s1r{stage1_replan_used}-{idx:02d}"}
                ev = _evaluate_candidate_with_repairs(
                    project,
                    context,
                    prop_context,
                    init_state,
                    raw_cand,
                    session,
                    call_options=call_options,
                    agent_b_init_options=agent_b_init_options,
                    goal_mode=goal_mode,
                    enable_layer1=enable_layer1,
                    agent_b_repairs=agent_b_repairs,
                    feedback_hint=fb_text,
                )
                record_eval(ev, f"stage1_replan_{stage1_replan_used}")
                if ev["status"] != "executable":
                    failed_evals.append(ev)
                if counterexample_found:
                    break

        # Stage 2: Property-Guided Escalation
        while not counterexample_found and valid_seeds and stage2_escalation_used < stage2_escalations:
            stage2_escalation_used += 1
            best = max(valid_seeds, key=lambda s: _candidate_score(s, init_state))
            prior_summary = [
                {
                    "phase": s["phase"],
                    "steps": [t.get("function") for t in s["replay"].get("resolved_transactions", [])],
                    "violation": bool(s["replay"].get("target_property_violation")),
                }
                for s in valid_seeds
            ]
            esc_fb = _build_escalation_feedback(best, prop_context, init_state, stage2_escalation_used, prior_summary)
            try:
                esc_plan, _ = generate_candidates(
                    context,
                    max_candidates=2,
                    max_steps=max_steps,
                    min_steps=2,
                    use_shared_prefixes=False,
                    goal_mode=goal_mode,
                    repair_feedback=esc_fb,
                    tag=f"AgentA_{task['global_task_id']}_{project}_{arm}_s2esc{stage2_escalation_used}",
                    call_options=call_options,
                )
                esc_cands = [r for r in esc_plan.get("property_sequences", []) if r.get("property_id") == property_id]
            except Exception as exc:
                all_eval_logs.append({"phase": f"s2_esc{stage2_escalation_used}_error", "error": str(exc)[:600]})
                break
            for idx, raw_cand in enumerate(esc_cands, start=1):
                raw_cand = {**raw_cand, "candidate_id": f"{arm}-s2e{stage2_escalation_used}-{idx:02d}"}
                ev = _evaluate_candidate_with_repairs(
                    project,
                    context,
                    prop_context,
                    init_state,
                    raw_cand,
                    session,
                    call_options=call_options,
                    agent_b_init_options=agent_b_init_options,
                    goal_mode=goal_mode,
                    enable_layer1=enable_layer1,
                    agent_b_repairs=agent_b_repairs,
                    feedback_hint=esc_fb,
                )
                record_eval(ev, f"stage2_escalation_{stage2_escalation_used}")
                if counterexample_found:
                    break

        seed_gen_seconds = round(time.monotonic() - seed_gen_started, 3)

        # Select top diverse valid seeds (counterexamples first)
        ranked_seeds = sorted(valid_seeds, key=lambda s: _candidate_score(s, init_state), reverse=True)[:max_kept_seeds]
        written_files: list[str] = []
        frozen_seeds: list[dict[str, Any]] = []
        for entry in ranked_seeds:
            sid = new_seed_id()
            p = write_corpus(
                project,
                entry["candidate"],
                entry["replay"]["resolved_transactions"],
                context,
                seed_bank_dir,
                replay=entry["replay"],
                seed_id=sid,
            )
            written_files.append(str(p.relative_to(arm_root)))
            frozen_seeds.append(
                {
                    "seed_id": sid,
                    "corpus_file": str(p.relative_to(arm_root)),
                    "phase": entry["phase"],
                    "target_property_violation": bool(entry["replay"].get("target_property_violation")),
                    "resolved_transactions": entry["replay"].get("resolved_transactions", []),
                    "transactions_summary": [
                        {
                            "index": tx.get("index"),
                            "function": tx.get("function"),
                            "status": tx.get("status"),
                        }
                        for tx in entry["replay"].get("transactions", [])
                    ],
                    "environment": runtime,
                    "contract_address": runtime["harness_address"],
                }
            )

    api_usage = _api_summary(api_log)
    seed_gen_result = {
        "completed": True,
        "global_task_id": task["global_task_id"],
        "group": task["group"],
        "project": project,
        "property_id": property_id,
        "property_name": property_name,
        "arm": arm,
        "sender_pool": sender_pool,
        "valid_seed_count": len(valid_seeds),
        "injected_seed_count": len(written_files),
        "written_seed_files": written_files,
        "anvil_counterexample": counterexample_found,
        "layer1_repairs_applied": layer1_repair_total,
        "stage1_replans_used": stage1_replan_used,
        "stage2_escalations_used": stage2_escalation_used,
        "seed_gen_seconds": seed_gen_seconds,
        "api_usage": api_usage,
        "eval_trace": all_eval_logs,
        "frozen_seeds": frozen_seeds,
    }
    seed_gen_path.write_text(json.dumps(seed_gen_result, ensure_ascii=False, indent=2), encoding="utf-8")
    return seed_gen_result


def _run_echidna_locked(
    project: str,
    corpus_dir: Path,
    *,
    property_name: str,
    test_limit: int,
    timeout: int,
    seed: int,
    seq_len: int,
    sender_pool: list[str] | None,
) -> dict[str, Any]:
    with ECHIDNA_LOCK:
        res = run_echidna(
            project,
            corpus_dir,
            property_name=property_name,
            test_limit=test_limit,
            timeout=timeout,
            seed=seed,
            test_mode="property",
            property_prefix=property_name,
            seq_len=seq_len,
            stop_on_fail=True,
            disable_slither=True,
            sender_pool=sender_pool,
        )
        lcov = _parse_lcov_metrics(corpus_dir)
    return {
        "seed": seed,
        "status": res.get("status"),
        "exit_code": res.get("exit_code"),
        "timed_out": res.get("timed_out"),
        "loaded_seed_count": res.get("loaded_seed_count", 0),
        "replayed_sequence_count": res.get("replayed_sequence_count", 0),
        "falsified": bool(res.get("property_failures")),
        "property_failures": res.get("property_failures", []),
        "elapsed_seconds": res.get("elapsed_seconds"),
        "unique_instructions": res.get("unique_instructions"),
        "fuzzing_transactions": res.get("fuzzing_transactions"),
        **lcov,
    }


def _agg_mean(vals: list[float | int | None]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    return round(statistics.mean(clean), 3) if clean else None


def _agg_median(vals: list[float | int | None]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    return round(statistics.median(clean), 3) if clean else None


def _resolve_seed_path(arm_root: Path, entry: str) -> Path:
    p = arm_root / entry
    if p.is_file():
        return p
    alt = arm_root / "seed_bank" / "coverage" / Path(entry).name
    if alt.is_file():
        return alt
    return arm_root / "seed_bank" / Path(entry).name


def run_task_arm(
    task: dict[str, Any],
    arm: str,
    out_dir: Path,
    *,
    seeds: list[int],
    echidna_limit: int,
    echidna_timeout: int,
    seq_len: int,
    max_steps: int,
    token_budget: int,
) -> dict[str, Any]:
    task_dir = out_dir / _safe_task_dirname(task)
    arm_root = task_dir / arm
    arm_result_path = arm_root / "arm_result.json"
    if arm_result_path.is_file():
        cached = json.loads(arm_result_path.read_text(encoding="utf-8"))
        if cached.get("completed") and cached.get("evaluated_seeds") == seeds:
            return cached

    arm_root.mkdir(parents=True, exist_ok=True)
    project = task["project"]
    property_name = task["property_name"]

    if arm == "native":
        seed_gen = {
            "completed": True,
            "sender_pool": None,
            "valid_seed_count": 0,
            "injected_seed_count": 0,
            "written_seed_files": [],
            "anvil_counterexample": False,
            "layer1_repairs_applied": 0,
            "stage1_replans_used": 0,
            "stage2_escalations_used": 0,
            "seed_gen_seconds": 0.0,
            "api_usage": {
                "request_attempts": 0,
                "failed_request_attempts": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "estimated_cost_usd_offpeak": "0",
                "estimated_cost_usd_peak": "0",
            },
        }
        seed_only_eval = None
    else:
        seed_gen = _synthesize_seeds(
            task,
            arm,
            arm_root,
            max_steps=max_steps,
            token_budget=token_budget,
        )
        # Seed-only replay verification (testLimit=0)
        seed_only_path = arm_root / "echidna_seed_only_eval.json"
        if seed_only_path.is_file():
            seed_only_eval = json.loads(seed_only_path.read_text(encoding="utf-8"))
        elif seed_gen["written_seed_files"]:
            so_dir = arm_root / "echidna_seed_only"
            if so_dir.exists():
                shutil.rmtree(so_dir)
            (so_dir / "coverage").mkdir(parents=True, exist_ok=True)
            for fname in seed_gen["written_seed_files"]:
                src = _resolve_seed_path(arm_root, fname)
                shutil.copy2(src, so_dir / "coverage" / src.name)
            seed_only_eval = _run_echidna_locked(
                project,
                so_dir,
                property_name=property_name,
                test_limit=0,
                timeout=25,
                seed=seeds[0],
                seq_len=seq_len,
                sender_pool=seed_gen["sender_pool"],
            )
            seed_only_path.write_text(json.dumps(seed_only_eval, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            seed_only_eval = None

    # Multi-seed paired Echidna fuzz evaluation
    per_seed_evals: list[dict[str, Any]] = []
    for seed in seeds:
        ev_path = arm_root / f"echidna_fuzz_seed_{seed}.json"
        if ev_path.is_file():
            ev_res = json.loads(ev_path.read_text(encoding="utf-8"))
        else:
            fuzz_dir = arm_root / f"echidna_fuzz_{seed}"
            if fuzz_dir.exists():
                shutil.rmtree(fuzz_dir)
            (fuzz_dir / "coverage").mkdir(parents=True, exist_ok=True)
            for fname in seed_gen["written_seed_files"]:
                src = _resolve_seed_path(arm_root, fname)
                shutil.copy2(src, fuzz_dir / "coverage" / src.name)
            ev_res = _run_echidna_locked(
                project,
                fuzz_dir,
                property_name=property_name,
                test_limit=echidna_limit,
                timeout=echidna_timeout,
                seed=seed,
                seq_len=seq_len,
                sender_pool=seed_gen["sender_pool"],
            )
            ev_path.write_text(json.dumps(ev_res, ensure_ascii=False, indent=2), encoding="utf-8")
        per_seed_evals.append(ev_res)

    falsified_count = sum(1 for r in per_seed_evals if r.get("falsified"))
    falsified_times = [r["elapsed_seconds"] for r in per_seed_evals if r.get("falsified") and r.get("elapsed_seconds") is not None]
    result = {
        "completed": True,
        "global_task_id": task["global_task_id"],
        "group": task["group"],
        "source_type": task.get("source_type"),
        "dependency_type": task.get("dependency_type"),
        "project": project,
        "property_id": task["property_id"],
        "property_name": property_name,
        "arm": arm,
        "evaluated_seeds": seeds,
        "valid_seed_count": seed_gen["valid_seed_count"],
        "injected_seed_count": seed_gen["injected_seed_count"],
        "anvil_counterexample": seed_gen["anvil_counterexample"],
        "layer1_repairs_applied": seed_gen["layer1_repairs_applied"],
        "stage1_replans_used": seed_gen["stage1_replans_used"],
        "stage2_escalations_used": seed_gen["stage2_escalations_used"],
        "seed_gen_seconds": seed_gen["seed_gen_seconds"],
        "api_usage": seed_gen["api_usage"],
        "echidna_seed_only": seed_only_eval,
        "echidna_seed_only_falsified": bool((seed_only_eval or {}).get("falsified")),
        "echidna_seed_only_instructions": (seed_only_eval or {}).get("unique_instructions"),
        "echidna_seed_only_lcov_hit": (seed_only_eval or {}).get("lcov_lines_hit"),
        "echidna_fuzz_per_seed": per_seed_evals,
        "echidna_fuzz_falsified_runs": falsified_count,
        "echidna_fuzz_total_runs": len(per_seed_evals),
        "echidna_fuzz_any_falsified": falsified_count > 0,
        "echidna_fuzz_all_falsified": falsified_count == len(per_seed_evals) and len(per_seed_evals) > 0,
        "echidna_fuzz_mean_elapsed": _agg_mean([r.get("elapsed_seconds") for r in per_seed_evals]),
        "echidna_fuzz_median_ttfb": _agg_median(falsified_times),
        "echidna_fuzz_mean_instructions": _agg_mean([r.get("unique_instructions") for r in per_seed_evals]),
        "echidna_fuzz_median_instructions": _agg_median([r.get("unique_instructions") for r in per_seed_evals]),
        "echidna_fuzz_mean_lcov_hit": _agg_mean([r.get("lcov_lines_hit") for r in per_seed_evals]),
        "echidna_fuzz_mean_lcov_found": _agg_mean([r.get("lcov_lines_found") for r in per_seed_evals]),
        "echidna_fuzz_mean_lcov_pct": _agg_mean([r.get("lcov_line_coverage_pct") for r in per_seed_evals]),
    }
    arm_result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--groups", nargs="*", default=None, help="按 group 筛选，例如 A1_PublicClassic A2_DeFiStateful")
    parser.add_argument("--task-ids", nargs="*", default=None, help="按 global_task_id 筛选，例如 T001 T002")
    parser.add_argument("--arms", nargs="*", default=["native", "oneshot", "stage1_only", "hybrid"])
    parser.add_argument("--extra-a2-arms", nargs="*", default=[], help="仅针对 A2_DeFiStateful 追加运行的臂，如 no_layer1")
    parser.add_argument("--seeds", type=int, nargs="*", default=DEFAULT_SEEDS)
    parser.add_argument("--echidna-limit", type=int, default=50000)
    parser.add_argument("--echidna-timeout", type=int, default=60)
    parser.add_argument("--seq-len", type=int, default=10)
    parser.add_argument("--max-steps", type=int, default=10)
    parser.add_argument("--token-budget", type=int, default=400000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--summary-name", type=str, default="m3_summary.json")
    args = parser.parse_args()

    tasks = json.loads(args.manifest.read_text(encoding="utf-8"))
    selected = []
    for t in tasks:
        if args.groups and t["group"] not in args.groups:
            continue
        if args.task_ids and t["global_task_id"] not in args.task_ids:
            continue
        selected.append(t)

    jobs: list[tuple[dict[str, Any], str]] = []
    for t in selected:
        task_arms = list(args.arms)
        if t["group"] == "A2_DeFiStateful":
            for ea in args.extra_a2_arms:
                if ea not in task_arms:
                    task_arms.append(ea)
        for arm in task_arms:
            jobs.append((t, arm))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    _log(
        f"=== M3 Experiment Start | tasks={len(selected)} | jobs={len(jobs)} | "
        f"seeds={args.seeds} | limit={args.echidna_limit} | workers={args.workers} ==="
    )

    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    done_count = 0
    started = time.monotonic()

    def _worker(job: tuple[dict[str, Any], str]) -> dict[str, Any]:
        task, arm = job
        return run_task_arm(
            task,
            arm,
            args.out_dir,
            seeds=args.seeds,
            echidna_limit=args.echidna_limit,
            echidna_timeout=args.echidna_timeout,
            seq_len=args.seq_len,
            max_steps=args.max_steps,
            token_budget=args.token_budget,
        )

    if args.workers <= 1:
        for job in jobs:
            t, arm = job
            try:
                res = _worker(job)
                results.append(res)
                done_count += 1
                _log(
                    f"[{done_count}/{len(jobs)}] {t['global_task_id']} {t['project']} ({arm}) | "
                    f"seeds={res['valid_seed_count']} anvil={res['anvil_counterexample']} "
                    f"so={res['echidna_seed_only_falsified']} "
                    f"fuzz={res['echidna_fuzz_falsified_runs']}/{res['echidna_fuzz_total_runs']} "
                    f"ttfb={res['echidna_fuzz_median_ttfb']}s "
                    f"instr={res['echidna_fuzz_mean_instructions']} "
                    f"lcov={res['echidna_fuzz_mean_lcov_hit']}/{res['echidna_fuzz_mean_lcov_found']} "
                    f"tok={res['api_usage'].get('total_tokens', 0)}"
                )
            except Exception as exc:
                done_count += 1
                err = {"global_task_id": t["global_task_id"], "project": t["project"], "arm": arm, "error": str(exc)[:800]}
                errors.append(err)
                _log(f"[{done_count}/{len(jobs)}] ERROR {t['global_task_id']} {t['project']} ({arm}): {exc}")
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            future_map = {pool.submit(_worker, job): job for job in jobs}
            for fut in as_completed(future_map):
                t, arm = future_map[fut]
                done_count += 1
                try:
                    res = fut.result()
                    results.append(res)
                    _log(
                        f"[{done_count}/{len(jobs)}] {t['global_task_id']} {t['project']} ({arm}) | "
                        f"seeds={res['valid_seed_count']} anvil={res['anvil_counterexample']} "
                        f"so={res['echidna_seed_only_falsified']} "
                        f"fuzz={res['echidna_fuzz_falsified_runs']}/{res['echidna_fuzz_total_runs']} "
                        f"ttfb={res['echidna_fuzz_median_ttfb']}s "
                        f"instr={res['echidna_fuzz_mean_instructions']} "
                        f"lcov={res['echidna_fuzz_mean_lcov_hit']}/{res['echidna_fuzz_mean_lcov_found']} "
                        f"tok={res['api_usage'].get('total_tokens', 0)}"
                    )
                except Exception as exc:
                    err = {"global_task_id": t["global_task_id"], "project": t["project"], "arm": arm, "error": str(exc)[:800]}
                    errors.append(err)
                    _log(f"[{done_count}/{len(jobs)}] ERROR {t['global_task_id']} {t['project']} ({arm}): {exc}")

    # Deterministic sort by task_id then arm order
    arm_order = {"native": 0, "oneshot": 1, "no_layer1": 2, "stage1_only": 3, "hybrid": 4}
    results.sort(key=lambda r: (r["global_task_id"], arm_order.get(r["arm"], 99)))

    total_tokens = sum(int(r.get("api_usage", {}).get("total_tokens", 0)) for r in results)
    total_offpeak = sum(
        (Decimal(str(r.get("api_usage", {}).get("estimated_cost_usd_offpeak", "0"))) for r in results),
        Decimal(0),
    )
    total_peak = sum(
        (Decimal(str(r.get("api_usage", {}).get("estimated_cost_usd_peak", "0"))) for r in results),
        Decimal(0),
    )

    summary_payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "config": {
            "manifest": str(args.manifest.relative_to(ROOT)),
            "groups": args.groups,
            "task_ids": args.task_ids,
            "arms": args.arms,
            "extra_a2_arms": args.extra_a2_arms,
            "seeds": args.seeds,
            "echidna_limit": args.echidna_limit,
            "echidna_timeout": args.echidna_timeout,
            "seq_len": args.seq_len,
            "max_steps": args.max_steps,
        },
        "total_jobs": len(jobs),
        "completed_jobs": len(results),
        "error_jobs": len(errors),
        "total_tokens": total_tokens,
        "total_estimated_cost_usd_offpeak": str(total_offpeak),
        "total_estimated_cost_usd_peak": str(total_peak),
        "errors": errors,
        "results": results,
    }
    summary_path = args.out_dir / args.summary_name
    summary_path.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(
        f"=== M3 Finished | completed={len(results)}/{len(jobs)} errors={len(errors)} "
        f"tokens={total_tokens} cost_offpeak=${total_offpeak} elapsed={summary_payload['elapsed_seconds']}s ==="
    )
    _log(f"Summary saved to: {summary_path}")


if __name__ == "__main__":
    main()
