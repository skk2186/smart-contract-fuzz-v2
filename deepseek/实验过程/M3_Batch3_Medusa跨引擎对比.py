#!/usr/bin/env python3
"""M3-Batch 3 (RQ4): Medusa 1.5.1 跨引擎对比实验（Native Medusa vs Seeded Medusa，零额外 LLM 成本）。

直接复用 M3-Batch 1 已冻结的 hybrid 种子（frozen_seeds），按 Medusa 1.5.1 原生 call_sequences JSON 格式编码，
在独立 exportDirectory 中执行，与 Echidna 完全隔离。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / ".tools/phase43-runtime-py311"),
    str(ROOT / "deepseek"),
    str(ROOT / "func/功能"),
]

from eth_abi import encode as abi_encode
from eth_utils import keccak, to_checksum_address
from 属性种子上下文 import PROJECTS

MEDUSA_BIN = ROOT / ".tools/medusa/linux/medusa"
DEFAULT_MANIFEST = (
    ROOT
    / "func/测试过程/SCFuzzBench公开项目接入/结果/M2Plus大规模基准集/dataset_manifest_100.json"
)
M3_DIR = ROOT / "deepseek/结果/M3论文正式实验"
DEFAULT_OUT_DIR = ROOT / "deepseek/结果/M3论文正式实验/Medusa跨引擎对比"


def _canonical_type(item: dict[str, Any]) -> str:
    raw = item["type"]
    if not raw.startswith("tuple"):
        return raw
    suffix = raw[len("tuple") :]
    components = item.get("components", [])
    return "(" + ",".join(_canonical_type(part) for part in components) + ")" + suffix


def _abi_value(item: dict[str, Any], value: Any) -> Any:
    raw_type = item["type"]
    array_match = re.fullmatch(r"(.*)(\[[0-9]*\])", raw_type)
    if array_match:
        subtype = array_match.group(1)
        element = dict(item, type=subtype)
        return [_abi_value(element, part) for part in value]
    if raw_type.startswith("tuple"):
        components = item.get("components", [])
        if isinstance(value, dict):
            value = [value.get(c.get("name")) for c in components]
        return tuple(_abi_value(c, p) for c, p in zip(components, value))
    if raw_type == "bytes" or re.fullmatch(r"bytes[0-9]+", raw_type):
        if isinstance(value, str) and value.startswith("0x"):
            return bytes.fromhex(value[2:])
        return bytes(value)
    if raw_type == "address":
        return to_checksum_address(value)
    if raw_type.startswith(("uint", "int")):
        return int(value)
    return value


def _method_abi(abi: list[dict[str, Any]], signature: str) -> dict[str, Any]:
    for entry in abi:
        if entry.get("type") != "function":
            continue
        canonical = f"{entry.get('name')}({','.join(_canonical_type(x) for x in entry.get('inputs', []))})"
        if canonical == signature:
            return entry
    raise ValueError(f"ABI 中未找到函数签名：{signature}")


def _safe_task_dirname(task: dict[str, Any]) -> str:
    return f"{task['global_task_id']}_{task['project']}_{task['property_name'][:36]}"


def _encode_frozen_seed_for_medusa(
    frozen_seed: dict[str, Any],
    abi: list[dict[str, Any]],
    medusa_target_addr: str,
    gas_limit: int = 12_500_000,
) -> list[dict[str, Any]]:
    seq: list[dict[str, Any]] = []
    sender_nonces: dict[str, int] = {}
    for tx in frozen_seed.get("resolved_transactions", []):
        sig = tx["function"]
        args = tx["arguments"]
        method = _method_abi(abi, sig)
        inputs = method.get("inputs", [])
        types = [_canonical_type(x) for x in inputs]
        encoded_args = [_abi_value(x, v) for x, v in zip(inputs, args)]
        calldata = keccak(text=sig)[:4] + abi_encode(types, encoded_args)
        sender = to_checksum_address(tx["sender"]).lower()
        nonce = sender_nonces.get(sender, 0)
        sender_nonces[sender] = nonce + 1
        val = int(tx.get("value_wei", 0))
        seq.append(
            {
                "call": {
                    "from": sender,
                    "to": medusa_target_addr.lower(),
                    "nonce": nonce,
                    "value": hex(val),
                    "gasLimit": gas_limit,
                    "gasPrice": "0x0",
                    "gasFeeCap": "0x0",
                    "gasTipCap": "0x0",
                    "data": "0x" + calldata.hex(),
                    "AccessList": None,
                    "SkipNonceChecks": True,
                    "SkipFromEOACheck": True,
                },
                "blockNumberDelay": int(tx.get("delay_blocks", 1)),
                "blockTimestampDelay": int(tx.get("delay_seconds", 1)),
            }
        )
    return seq


def _parse_medusa_lcov(corpus_dir: Path) -> dict[str, Any]:
    lcov_files = list(corpus_dir.rglob("*.lcov")) + list(corpus_dir.rglob("lcov.info"))
    if not lcov_files:
        return {"lcov_lines_found": None, "lcov_lines_hit": None, "lcov_line_coverage_pct": None}
    lf, lh, da_t, da_h = 0, 0, 0, 0
    for lf_path in lcov_files:
        for line in lf_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("LF:"):
                lf += int(line[3:].strip() or 0)
            elif line.startswith("LH:"):
                lh += int(line[3:].strip() or 0)
            elif line.startswith("DA:"):
                parts = line[3:].strip().split(",")
                if len(parts) >= 2:
                    da_t += 1
                    if int(parts[1].strip() or 0) > 0:
                        da_h += 1
    found = lf if lf > 0 else da_t
    hit = lh if lf > 0 else da_h
    pct = round(100.0 * hit / found, 2) if found > 0 else 0.0
    return {"lcov_lines_found": found, "lcov_lines_hit": hit, "lcov_line_coverage_pct": pct}


def _build_medusa_config(
    project: str,
    property_name: str,
    run_dir: Path,
    corpus_dir: Path,
    *,
    test_limit: int,
    timeout: int,
    seq_len: int,
    senders: list[str],
) -> tuple[Path, dict[str, str]]:
    conf = PROJECTS[project]
    deployment = conf.get("deployment", {})
    deployer = str(deployment.get("deployer", "0x0000000000000000000000000000000000030000"))
    solc_version = str(conf.get("solc_version", "0.8.20"))
    solc_bin = (
        conf.get("solc")
        or str(Path.home() / f".solc-select/artifacts/solc-{solc_version}/solc-{solc_version}")
    )
    target_path = conf.get("fuzzer_target")
    if not target_path:
        # fallback for legacy real projects
        raise ValueError(f"Project {project} missing fuzzer_target")
    contract_name = conf["contract"]

    export_dir = run_dir / "crytic-export"
    export_dir.mkdir(parents=True, exist_ok=True)
    compile_args = ["--solc", solc_bin]
    if conf.get("remaps"):
        compile_args.extend(["--solc-remaps", conf["remaps"]])
    if conf.get("solc_args"):
        compile_args.extend(["--solc-args", conf["solc_args"]])

    cfg = {
        "fuzzing": {
            "workers": 1,
            "workerResetLimit": 50,
            "timeout": timeout,
            "testLimit": test_limit,
            "shrinkLimit": 100,
            "callSequenceLength": seq_len,
            "pruneFrequency": 5,
            "corpusDirectory": str(corpus_dir.resolve()),
            "coverageEnabled": True,
            "coverageFormats": ["lcov"],
            "coverageExclusions": [],
            "revertReporterEnabled": False,
            "targetContracts": [contract_name],
            "predeployedContracts": {},
            "targetContractsBalances": [],
            "constructorArgs": {},
            "deployerAddress": deployer,
            "senderAddresses": senders,
            "blockNumberDelayMax": 60480,
            "blockTimestampDelayMax": 86400,
            "transactionGasLimit": 12500000,
            "testing": {
                "stopOnFailedTest": True,
                "stopOnFailedContractMatching": False,
                "stopOnNoTests": False,
                "testAllContracts": False,
                "testViewMethods": False,
                "verbosity": 1,
                "assertionTesting": {
                    "enabled": False,
                    "panicCodeConfig": {
                        "failOnCompilerInsertedPanic": False,
                        "failOnAssertion": False,
                        "failOnArithmeticUnderflow": False,
                        "failOnDivideByZero": False,
                        "failOnEnumTypeConversionOutOfBounds": False,
                        "failOnIncorrectStorageAccess": False,
                        "failOnPopEmptyArray": False,
                        "failOnOutOfBoundsArrayAccess": False,
                        "failOnAllocateTooMuchMemory": False,
                        "failOnCallUninitializedVariable": False,
                    },
                },
                "propertyTesting": {
                    "enabled": True,
                    "testPrefixes": [property_name],
                },
                "optimizationTesting": {
                    "enabled": False,
                    "testPrefixes": ["optimize_"],
                },
                "targetFunctionSignatures": [],
                "excludeFunctionSignatures": [],
            },
            "chainConfig": {
                "codeSizeCheckDisabled": True,
                "cheatCodes": {"cheatCodesEnabled": False, "enableFFI": False},
                "skipAccountChecks": True,
                "forkConfig": {"forkModeEnabled": False, "rpcUrl": "", "rpcBlock": 1, "poolSize": 20},
            },
        },
        "compilation": {
            "platform": "crytic-compile",
            "platformConfig": {
                "target": str((ROOT / target_path).resolve()),
                "solcVersion": solc_version,
                "exportDirectory": str(export_dir.resolve()),
                "args": compile_args,
            },
        },
        "slither": {"useSlither": False, "cachePath": "", "args": []},
        "logging": {"level": "info", "logDirectory": "", "noColor": True},
    }
    cfg_path = run_dir / "medusa.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    env = {
        **os.environ,
        "SOLC_VERSION": solc_version,
        "PATH": str(ROOT / ".tools/olympia-venv/bin")
        + os.pathsep
        + str(ROOT / ".tools/foundry/bin")
        + os.pathsep
        + os.environ.get("PATH", ""),
    }
    return cfg_path, env


def _parse_medusa_output(output: str, property_name: str) -> dict[str, Any]:
    # Medusa prints lines like: "[FAILED] Property Test: Contract.echidna_xxx()" or "FAILED" / "PASSED"
    failed_pat = re.compile(rf"\[FAILED\].*{re.escape(property_name)}", re.IGNORECASE)
    passed_pat = re.compile(rf"\[PASSED\].*{re.escape(property_name)}", re.IGNORECASE)
    falsified = bool(failed_pat.search(output))
    passed = bool(passed_pat.search(output))
    calls_matches = re.findall(r"calls:\s*(\d+)", output, re.IGNORECASE)
    total_calls = max((int(x) for x in calls_matches), default=None)
    # Deployed contract address if logged
    addr_match = re.search(r"Deployed\s+\S+\s+at\s+(0x[0-9a-fA-F]{40})", output)
    deployed_addr = addr_match.group(1) if addr_match else None
    initialized_corpus = "Initializing corpus..." in output
    return {
        "falsified": falsified,
        "passed": passed,
        "total_calls": total_calls,
        "deployed_address": deployed_addr,
        "corpus_initialized": initialized_corpus,
    }


def run_medusa_target(
    task: dict[str, Any],
    out_dir: Path,
    *,
    test_limit: int,
    timeout: int,
    seq_len: int,
) -> dict[str, Any]:
    tid = task["global_task_id"]
    proj = task["project"]
    prop_name = task["property_name"]
    task_out = out_dir / _safe_task_dirname(task)
    res_path = task_out / "medusa_pair_result.json"
    if res_path.is_file():
        cached = json.loads(res_path.read_text(encoding="utf-8"))
        if cached.get("completed"):
            return cached

    conf = PROJECTS[proj]
    artifact = json.loads(Path(conf["artifact"]).read_text(encoding="utf-8"))
    abi = artifact.get("abi", [])
    default_senders = list(conf.get("senders") or [
        "0x0000000000000000000000000000000000010000",
        "0x0000000000000000000000000000000000020000",
        "0x0000000000000000000000000000000000030000",
        "0x0000000000000000000000000000000000040000",
        "0x0000000000000000000000000000000000050000",
    ])
    default_target_addr = str(
        conf.get("deployment", {}).get("contract_address", "0xA647ff3c36cFab592509E13860ab8c4F28781a66")
    )

    # Load frozen hybrid seeds from M3-Batch 1
    b1_seed_gen = M3_DIR / _safe_task_dirname(task) / "hybrid/seed_gen_result.json"
    frozen_seeds: list[dict[str, Any]] = []
    senders = default_senders
    if b1_seed_gen.is_file():
        sg = json.loads(b1_seed_gen.read_text(encoding="utf-8"))
        frozen_seeds = sg.get("frozen_seeds", [])
        if sg.get("sender_pool"):
            senders = sg["sender_pool"]

    def _exec_one(mode: str, inject_seeds: list[dict[str, Any]], target_addr: str) -> dict[str, Any]:
        run_dir = task_out / mode
        if run_dir.exists():
            shutil.rmtree(run_dir)
        corpus_dir = run_dir / "corpus"
        (corpus_dir / "call_sequences").mkdir(parents=True, exist_ok=True)
        converted = 0
        convert_errors = []
        for idx, fs in enumerate(inject_seeds, start=1):
            try:
                seq = _encode_frozen_seed_for_medusa(fs, abi, target_addr)
                if seq:
                    (corpus_dir / "call_sequences" / f"hybrid_seed_{idx:02d}.json").write_text(
                        json.dumps(seq, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    converted += 1
            except Exception as exc:
                convert_errors.append(str(exc)[:200])

        cfg_path, env = _build_medusa_config(
            proj,
            prop_name,
            run_dir,
            corpus_dir,
            test_limit=test_limit,
            timeout=timeout,
            seq_len=seq_len,
            senders=senders,
        )
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [str(MEDUSA_BIN), "fuzz", "--config", str(cfg_path.resolve())],
                cwd=str(run_dir),
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout + 35,
            )
            rc = proc.returncode
            out = proc.stdout
            timed_out = False
        except subprocess.TimeoutExpired as exc:
            rc = None
            timed_out = True
            raw_out = exc.stdout or ""
            out = raw_out.decode("utf-8", errors="replace") if isinstance(raw_out, bytes) else raw_out
        elapsed = round(time.monotonic() - t0, 3)
        (run_dir / "medusa.log").write_text(out, encoding="utf-8")
        parsed = _parse_medusa_output(out, prop_name)
        lcov = _parse_medusa_lcov(corpus_dir)
        # cleanup heavy html/export artifacts
        for html_f in corpus_dir.rglob("*.html"):
            try:
                html_f.unlink()
            except OSError:
                pass
        return {
            "mode": mode,
            "exit_code": rc,
            "timed_out": timed_out,
            "elapsed_seconds": elapsed,
            "converted_seeds": converted,
            "convert_errors": convert_errors,
            **parsed,
            **lcov,
        }

    native_res = _exec_one("native_medusa", [], default_target_addr)
    medusa_addr = native_res.get("deployed_address") or default_target_addr
    if frozen_seeds:
        seeded_res = _exec_one("seeded_medusa", frozen_seeds, medusa_addr)
    else:
        seeded_res = {**native_res, "mode": "seeded_medusa", "reused_native_no_seed": True}

    pair = {
        "completed": True,
        "global_task_id": tid,
        "group": task["group"],
        "project": proj,
        "property_name": prop_name,
        "hybrid_seed_count": len(frozen_seeds),
        "medusa_target_address": medusa_addr,
        "native_medusa": native_res,
        "seeded_medusa": seeded_res,
    }
    task_out.mkdir(parents=True, exist_ok=True)
    res_path.write_text(json.dumps(pair, ensure_ascii=False, indent=2), encoding="utf-8")
    return pair


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--groups", nargs="*", default=["A1_PublicClassic", "A2_DeFiStateful"])
    parser.add_argument("--task-ids", nargs="*", default=None)
    parser.add_argument("--test-limit", type=int, default=50000)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--seq-len", type=int, default=10)
    parser.add_argument("--summary-name", type=str, default="batch3_medusa_48targets_summary.json")
    args = parser.parse_args()

    tasks = json.loads(args.manifest.read_text(encoding="utf-8"))
    selected = [
        t for t in tasks
        if (not args.groups or t["group"] in args.groups)
        and (not args.task_ids or t["global_task_id"] in args.task_ids)
    ]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    print(f"=== M3-Batch 3 Medusa 1.5.1 Cross-Engine | tasks={len(selected)} | limit={args.test_limit} | timeout={args.timeout}s ===", flush=True)

    rows = []
    errors = []
    started = time.monotonic()
    for idx, t in enumerate(selected, start=1):
        try:
            r = run_medusa_target(
                t, args.out_dir, test_limit=args.test_limit, timeout=args.timeout, seq_len=args.seq_len
            )
            rows.append(r)
            nm = r["native_medusa"]
            sm = r["seeded_medusa"]
            print(
                f"[{idx:02d}/{len(selected)}] {t['global_task_id']} {t['project']:28s} | "
                f"seeds={r['hybrid_seed_count']} | "
                f"NativeMedusa: fals={nm['falsified']} ({nm['elapsed_seconds']}s, lcov={nm['lcov_lines_hit']}/{nm['lcov_lines_found']}) | "
                f"SeededMedusa: fals={sm['falsified']} ({sm['elapsed_seconds']}s, loaded={sm.get('loaded_sequences', 0)}, lcov={sm['lcov_lines_hit']}/{sm['lcov_lines_found']})",
                flush=True,
            )
        except Exception as exc:
            errors.append({"global_task_id": t["global_task_id"], "project": t["project"], "error": str(exc)[:600]})
            print(f"[{idx:02d}/{len(selected)}] ERROR {t['global_task_id']} {t['project']}: {exc}", flush=True)

    nat_f = sum(1 for r in rows if r["native_medusa"]["falsified"])
    seed_f = sum(1 for r in rows if r["seeded_medusa"]["falsified"])
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "total_tasks": len(selected),
        "completed_tasks": len(rows),
        "error_tasks": len(errors),
        "native_medusa_falsified": nat_f,
        "seeded_medusa_falsified": seed_f,
        "errors": errors,
        "results": rows,
    }
    summary_path = args.out_dir / args.summary_name
    summary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"=== Medusa Batch 3 Done | Native={nat_f}/{len(rows)} vs Seeded={seed_f}/{len(rows)} | "
        f"errors={len(errors)} | elapsed={payload['elapsed_seconds']}s ===",
        flush=True,
    )


if __name__ == "__main__":
    main()
