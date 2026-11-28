# M3-Batch 1 进展：48 反例靶标多臂对比与消融正式实验结果（RQ1 & RQ3）

- **完成时间**：2026-11-28
- **实验驱动**：`deepseek/实验过程/M3论文全量实验.py`（冻结版）
- **汇总数据**：`deepseek/结果/M3论文正式实验/batch1_48targets_summary.json`
- **评测配置**：Echidna 2.3.2，3 组配对随机种子 `[20261201, 20261202, 20261203]`，`testLimit=50,000`，`timeout=60s`，`seqLen=10`，`stopOnFail=true`。共执行 198 个 `(task, arm)` 作业（`198/198` 完成，`0` 报错）。

---

## 一、实验前两项关键底层对齐修复（支撑 100% 跨环境保真度）

在正式启动 Batch 1 前的 `T046 (DeFiEscrowHashId)` 冒烟核验中，定位并修复了两处关键工程问题：
1. **Anvil–Echidna 区块时间与块号增量精确同步**（`func/功能/种子验证.py`）：Anvil 出块时默认推进 `(+1s, +1 block)`，此前写回 Echidna 语料时沿用了规划层的 `delay=[0, 0]`，导致所有依赖 `block.timestamp` / `block.number` 派生动态 `bytes32` 对象 ID 的合约在 Echidna 重放时发生 1 秒漂移。现已回填 Anvil 实测区块差值 `(tx_ts - prev_ts, tx_block - prev_block)`。
2. **分层推理加速（Tiered Reasoning）**（`deepseek/实验过程/双阶段执行反馈闭环.py`）：将深度推理（`thinking="enabled"`）集中于负责跨交易结构规划与属性深化的 Agent A，而 Agent B 的参数实例化与参数微调统一使用快速模式（`thinking="disabled"`），单靶耗时降低 5~9× 且消除 Agent B 在错误函数骨架上的无效耗时。
3. **A2 两受控合约偿付不变量修正**：修正 `DeFiEscrowHashId` 与 `DeFiAuctionTimeId` 原属性在零初始资金池下物理不可满足的笔误，同步重编与刷新 Slither 摘要及清单索引。

---

## 二、RQ1 & RQ3 核心结果表

### 2.1 全量 48 反例靶标总表（A1 42 外部公开/主网合约 + A2 6 DeFi 状态机合约）

| 实验臂 | 任一种子检出 (Any / 48) | 全 3 种子稳定检出 (All-3 / 48) | 成功运行占比 (Runs / 144) | Anvil 直接证伪 | Echidna Seed-Only 复现 | 中位数合成耗时 | 总 API 成本 (Off-peak) | 平均单靶成本 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`native`**（空语料 Echidna） | 24 / 48 (50.0%) | 15 / 48 (31.2%) | 56 / 144 (38.9%) | 0 | 0 | 0.00s | \$0.0000 | \$0.0000 |
| **`oneshot`**（无反馈单次 LLM） | 28 / 48 (58.3%) | 22 / 48 (45.8%) | 74 / 144 (51.4%) | 16 | 16 | 5.13s | \$0.0736 | \$0.0015 |
| **`stage1_only`**（消融 Stage 2） | 36 / 48 (75.0%) | 31 / 48 (64.6%) | 99 / 144 (68.8%) | 28 | 28 | 20.29s | \$0.4227 | \$0.0088 |
| **`hybrid`（完整系统）** | **38 / 48 (79.2%)** | **33 / 48 (68.8%)** | **105 / 144 (72.9%)** | **32** | **32** | 25.97s | **\$0.4512** | **\$0.0094** |

### 2.2 子集拆解

- **`A1_PublicClassic`（42 个纯外部公开/主网漏洞合约）**：
  - `native`: Any `24/42 (57.1%)` | All-3 `15/42 (35.7%)` | Runs `56/126`
  - `oneshot`: Any `27/42 (64.3%)` | All-3 `21/42 (50.0%)` | Runs `71/126`
  - `stage1_only`: Any `32/42 (76.2%)` | All-3 `27/42 (64.3%)` | Runs `87/126`
  - **`hybrid`**：Any **`34/42 (81.0%)`** | All-3 **`29/42 (69.0%)`** | Runs **`93/126`** | Anvil/SeedOnly `28/28`
- **`A2_DeFiStateful`（6 个受控 DeFi 状态机与动态 `bytes32` ID 消融靶标）**：
  - `native`: `0/6 (0.0%)`
  - `oneshot`: `1/6 (16.7%)`（仅 `DeFiGovDoubleVote`）
  - `no_layer1`（去除 Layer 1 运行时确定性绑定与约束修复）: `4/6 (66.7%)`，总成本 `\$0.0926`（中位数耗时 `57.30s`）
  - `stage1_only`: `4/6 (66.7%)`，总成本 `\$0.0864`
  - **`hybrid`**：**`4/6 (66.7%)`**（`DeFiGovDoubleVote`, `DeFiOracleLending`, `DeFiEscrowHashId`, `DeFiMultiSigBypass` 全部 3/3 种子 `0.229s–0.257s` 稳定证伪），总成本 **`\$0.0717`**（比 `no_layer1` 节省 **22.6%** 成本；在 `DeFiEscrowHashId` 单靶上 Token 消耗从 `79,995` 降至 `23,971`，节省 **70.0%**）。

---

## 三、关键发现与论文论据

1. **Anvil ↔ Echidna 零分歧（100% 跨环境复现保真度）**：全部 198 个作业中，所有 80 次 Anvil 证伪种子均在 Echidna `testLimit=0`（seed-only）下 100% 同步复现（`Disagreements = 0`）。
2. **单调清晰的消融阶梯**：
   - 全 3 种子稳定检出率：`native (31.2%)` → `oneshot (45.8%, +14.6pp)` → `stage1_only (64.6%, +18.8pp)` → `hybrid (68.8%, +4.2pp)`，总提升 **`+37.6 pp`（2.20×）**。
   - **Stage 2 属性深化** 相比 `stage1_only` 额外直接证伪 4 个靶标（AnvilCE `28 → 32`），包括 `SmartBugsTimeLock`、`SB_ERC20FrontRun` 等关键多步漏洞，而平均单靶成本仅增加 `\$0.0006`。
3. **显著 TTFB 加速**：在 `native` 与 `hybrid` 均检出的复杂多交易靶标上，TTFB 加速达 **3.67×–35.86×**：
   - `Wallet02Refund`: `10.076s → 0.281s` (**35.86×**)
   - `SB_DosAddress`: `3.854s → 0.375s` (**10.28×**)
   - `ToB_Exercise3`: `1.822s → 0.210s` (**8.68×**)
   - `SB_Wallet03WrongConstructor`: `1.170s → 0.198s` (**5.91×**)
   - `SB_OverflowSimpleAdd`: `0.825s → 0.169s` (**4.88×**)
   - `SB_Wallet04ConfusedSign`: `0.753s → 0.205s` (**3.67×**)
4. **未检出靶标边界分析（10/48）**：集中于动态存储槽 `keccak256(slot)` 下溢索引计算（`SB_ArbitraryLocationWrite`、`SB_MappingWrite`）、密码学原像与区块哈希预测（`SB_FindThisHash`、`SB_PredictBlockHash`、`SB_GuessRandomNumber`）、大整数乘法精确回绕（`CTETokenSale`）以及特定 100 次循环/复杂代理调用（`SB_Rubixi`、`SB_FibonacciBalance`），清晰刻画了 LLM 语义引导与 SMT 符号求解的互补边界。
