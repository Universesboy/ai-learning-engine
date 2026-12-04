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

## 提交前必跑

交付 PR 前按顺序跑完，全部通过才算完成，结果写进 PR 的「测试」段：
1. `python -m pytest -q`（用假 LLM，不需要 API key，约 12 秒）
2. `cd web && npm run typecheck`
3. 改了 `web/src` 时：`cd web && npm run build`，并把 `lengine/static/dist` 一起提交

前两步也在 CI（`.github/workflows/ci.yml`）里跑。

然后本地审查：运行 `/code-review`；diff 改到 `.github/sensitive-paths.txt` 里的路径时，再跑 `/security-review`。

审查最多 3 轮（审查 → 修复 = 1 轮）。第 2 轮起只审上一轮之后的新改动，不重复已报过的问题；同一类问题一次修完所有出现处。3 轮后仍有 Important 没解决，就停下，在 PR 里写清剩余问题和另一种实现思路，交给 Colin 决定。原因：后面几轮多半在挑早就存在的代码，连续卡住通常说明思路要换。

PR 描述用 `.github/pull_request_template.md`，「审查记录」里那一行 `审查：轮次=…；Important=…（已修 …）；Nit=…` 保持原格式，经验库靠它统计审查效果。


## 合并后跟进（确认上线）

PR 合并不等于上线（经验库 EXP-0051）。你开的 PR 由你跟到上线：
1. 开 PR 后订阅它的动态；CI 失败、冲突自己修；带 needs-colin 的告诉 Colin 在等他做什么。
2. 这个仓库是在 Colin 电脑上部署的（拉代码后 `npx wrangler deploy`，见 deploy/cloudflare/README.md），GitHub 上确认不了。合并后告诉 Colin 需要部署，并给出命令；他说部署了之后再冒烟。
3. 部署后，能测的改动实际用一遍（本地或线上）。
4. 在线程里回报一行：「已上线：部署 run 链接 + 提交短号」，或「未上线：卡在哪 + Colin 要做的一步（附链接）」。确认上线之前不说「完成」。

兜底：每天早上 experience-hub 的「上线状态看板」issue 汇总所有仓库的未合并、未上线、部署失败和定时任务失败，新问题会 @Colin（`tools/ship_watch.py`）。

## 敏感改动

改到 `.github/sensitive-paths.txt` 里的路径（学习数据库迁移、AI 密钥与模型、启动脚本和 CI）时，`Sensitive paths` 检查会加 `needs-colin` 标签并失败，等 Colin 本人加 `colin-ok`。Agent 不给 PR 加 `colin-ok`，不合并、也不开 auto-merge 带 `needs-colin` 的 PR；Colin 说「全部合并」时，也要把这类 PR 单独列出来等他点名确认。审查规则见 `REVIEW.md`。
