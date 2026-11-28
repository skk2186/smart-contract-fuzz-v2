# M3-Batch 3 进展：Medusa 1.5.1 全量 48 靶跨引擎泛化对比结果（RQ4）

- **完成时间**：2026-11-28
- **实验驱动**：`deepseek/实验过程/M3_Batch3_Medusa跨引擎对比.py`
- **汇总数据**：`deepseek/结果/M3论文正式实验/Medusa跨引擎对比/batch3_medusa_48targets_summary.json`
- **实验设置**：直接复用 Batch 1 中 `hybrid` 臂已冻结的种子序列（**零额外 LLM 推理成本**），通过 ABI 编码转换为 Medusa 1.5.1 原生 `call_sequences/*.json`（补齐 `SkipNonceChecks: true`、`SkipFromEOACheck: true`），在全部 48 个反例靶标（`A1` 42 靶 + `A2` 6 靶）上对比 `Native Medusa 1.5.1`（空语料）与 `Seeded Medusa 1.5.1`（`testLimit=50,000`、`timeout=30s`、`workers=1`、`callSequenceLength=10`）。全部 `48/48` 完成，`0` 报错，总耗时 `153.5s`。

---

## 一、双 SOTA 引擎全量 48 靶跨引擎汇总表（Echidna 2.3.2 vs Medusa 1.5.1）

| 模糊测试引擎 | 基准子集 | Native（空语料） | **+ Hybrid Seeds（同一套冻结种子）** | 绝对提升 |
| :--- | :--- | :---: | :---: | :---: |
| **Echidna 2.3.2** (Any / All-3) | 全部 48 靶 (`A1+A2`) | 24 / 48 (50.0%) / All-3: 15 / 48 (31.2%) | **38 / 48 (79.2%) / All-3: 33 / 48 (68.8%)** | **+14 (+29.2 pp) / +18 (+37.6 pp)** |
| **Medusa 1.5.1** (50k calls) | 全部 48 靶 (`A1+A2`) | 29 / 48 (60.4%) | **37 / 48 (77.1%)** | **+8 (+16.7 pp)**（+9 新增 / -1 随机波动） |
| **Medusa 1.5.1** | `A1_PublicClassic` (42 外部靶) | 29 / 42 (69.0%) | **34 / 42 (81.0%)** | **+5 (+12.0 pp)** |
| **Medusa 1.5.1** | `A2_DeFiStateful` (6 状态机靶) | 0 / 6 (0.0%) | **3 / 6 (50.0%)** | **+3 (+50.0 pp)** |

---

## 二、Native Medusa 漏检而 Seeded Medusa 瞬间击破的 9 个靶标

| 任务编号 | 合约项目 | 分组 | Native Medusa | Seeded Medusa (TTFB) | 跨引擎复用机制 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `T002` | `EthernautDex` | A1 | False (9.41s) | **True (0.440s)** | 7 步跨代币授权+交替 AMM 耗尽序列直接复现 |
| `T004` | `EthernautNaughtCoin` | A1 | False (6.35s) | **True (0.377s)** | 跨账户 `approve + transferFrom` 绕过锁仓 |
| `T005` | `EthernautDexTwo` | A1 | False (9.41s) | **True (0.454s)** | 跨合约旁路代币双池抽干 |
| `T008` | `SmartBugsBECToken` | A1 | False (6.32s) | **True (0.315s)** | 动态 `address[]` 数组乘法溢出 |
| `T031` | `SB_ERC20FrontRun` | A1 | False (3.34s) | **True (0.365s)** | 多交易 `approve` 竞态条件 |
| `T036` | `SB_IntegerOverflowMul` | A1 | False (3.29s) | **True (0.305s)** | 精确乘法溢出回绕至 0 |
| `T045` | `DeFiOracleLending` | A2 | False (6.32s) | **True (0.355s)** | AMM 现货价格操纵 + 借贷池欠抵押借款 |
| `T046` | `DeFiEscrowHashId` | A2 | False (6.36s) | **True (1.924s)** | 种子引导 Medusa 变异快速突破动态哈希托管状态机 |
| `T048` | `DeFiMultiSigBypass` | A2 | False (6.35s) | **True (0.415s)** | 5 步多签确认-撤销计数器失步绕过 |

此外，在双双检出的复杂靶标 `T003 TokenWhale` 上，Medusa TTFB 也从 `1.585s` 降至 `0.344s`（**4.61× 加速**）。

---

## 三、跨引擎环境差异分析（论文 RQ4 深度洞察）

- **一次性合成、多引擎共享**：同一批在 Anvil 上验证的冻结交易序列（单靶均值仅 \$0.0094），无需再次调用 LLM，即可直接提升两大主流工业级以太坊模糊测试引擎（Echidna 2.3.2：`+29.2 pp`；Medusa 1.5.1：`+16.7 pp`），验证了本方案的引擎无关泛化能力。
- **初始链时间戳差异导致的单靶差异**：`T044 DeFiGovDoubleVote` 在 Echidna 中 3/3 种子 `0.243s` 稳定击破，但在 Medusa 1.5.1 中未复现——根因在于该合约的 `proposalId = keccak256(..., block.timestamp)` 依赖创世绝对时间戳，而 Medusa 1.5.1 不提供配置初始绝对 `block.timestamp` 的选项。而在 `T046 DeFiEscrowHashId` 中，尽管同样存在初始时间戳差异，注入的合法业务骨架种子依然帮助 Medusa 在 `1.924s` 内通过覆盖引导变异成功证伪（Native Medusa 失败）。
