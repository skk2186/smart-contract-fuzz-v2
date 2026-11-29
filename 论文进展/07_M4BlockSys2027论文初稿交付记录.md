# M4 进展：BlockSys 2027 (Springer LNCS) 完整论文初稿交付记录

- **完成时间**：2026-11-29（较原定 2026-12-31 目标提前 1 个月交付完整初稿）
- **拟投会议与模板**：BlockSys 2027（Springer LNCS 官方模板 `llncs.cls` + `splncs04.bst`）
- **写作规范**：遵循 `E:\桂电\paper\BlockSys\.agents\skills` 中的 `ccf-humanization` → `ccf-common` → `ccf-paper-writer` → `ccf-visual-composer` → `ccf-integrity-auditor` 全链路规范。
- **论文目录**：`E:\桂电\paper\BlockSys\manuscript\`
  - 主手稿：`main.tex`（英文 Full Paper，约 6,100 词正文 + 5 图 + 4 表 + 18 篇真实核验文献，预计排版 13–15 页）
  - 参考文献：`references.bib`（18/18 篇通过外部来源核验作者全名、会议/期刊、年份与 DOI，零缺失、零冗余）
  - 模板文件：`llncs.cls`、`splncs04.bst`
  - 5 张图表（`figures/`）：
    - `fig1_architecture.png`（GuardSeed 三阶段系统架构图）
    - `fig2_ablation.pdf/png`（RQ1 & RQ3 48 靶消融对比图）
    - `fig3_dual_engine.pdf/png`（RQ4 Echidna 2.3.2 & Medusa 1.5.1 双引擎跨引擎泛化图）
    - `fig4_ttfb_speedup.pdf/png`（多交易复杂靶标 TTFB 加速比图）
    - `fig5_real_protocols.pdf/png`（RQ2 6 大真实多合约协议冷启动 LCOV & 指令覆盖双面板图）
  - Overleaf 一键编译包：`E:\桂电\paper\BlockSys\BlockSys2027_GuardSeed_Overleaf.zip`
- **待作者最终确认项**：
  1. 替换 `main.tex` 中的作者姓名、ORCID、通讯作者邮箱及致谢基金号（双盲投稿请替换为匿名占位）。
  2. 将 `BlockSys2027_GuardSeed_Overleaf.zip` 上传至 Overleaf 编译最终 PDF 并核查具体页码与浮动体位置。
  3. （可选）待图片生成配额恢复后，可将 `fig1_architecture.png` 中 Stage 1 文本补齐 `Layer 2` 字样与 `Δt / Δb` 数学符号精修为 G1。
