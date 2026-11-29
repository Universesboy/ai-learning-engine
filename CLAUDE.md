# CLAUDE.md

## 项目经验库

Colin 所有项目的经验沉淀在 https://github.com/Universesboy/experience-hub （本项目在经验库里的名字：`ai-learning-engine`）。

开工前（规划或实现任何功能之前）：
1. 如果 `../experience-hub` 不存在，先 `git clone https://github.com/Universesboy/experience-hub ../experience-hub`。
2. 运行 `python ../experience-hub/tools/exp.py brief --stage <plan|build|market|launch|mature> --tags <3–6 个相关标签> --project ai-learning-engine`。
3. 把适用的经验写成具体的实现或验收要求，在计划里列出用到的 EXP 编号；不适用的写一句原因。

收工后（PR 合并或一个阶段结束）：
1. `python ../experience-hub/tools/exp.py used <用到的 id> --result helpful|harmful`。
2. `python ../experience-hub/tools/exp.py harvest . --project ai-learning-engine --since <上次采集日期>`，按经验库 SYSTEM.md 第 4 节提炼新经验，在 experience-hub 开 PR。
