# 审查规则（AI Learning Engine）

给 `/code-review`、`/security-review` 和以后的云端 Code Review 用。项目背景见 CLAUDE.md 和 README.md，这里只写审查怎么判。

## 这里什么算 Important
- 学习历史丢失：迁移没有编号、没在改库前备份，或删表、删列、改已有数据没有回滚办法（EXP-0008，见 `lengine/db.py`）。
- AI 编造：知识图谱或讲解引用了书里不存在的页码或片段，没有证据也给结论（EXP-0018）。
- AI 成本：新的 AI 调用没记用量、绕过了按步骤选模型，默认用了更贵的模型（EXP-0016、EXP-0017）。
- 缺失画成 0：没学过、没复习的概念显示成掌握度 0 或估计值（EXP-0007）。
- 复习调度：FSRS 状态被重复更新或丢失，导致复习时间错乱。
- 密钥进仓库、日志或前端（EXP-0011）。
- 改了 `web/src` 却没重新构建并提交 `lengine/static/dist`，用户运行时看到旧页面。

## 每次必查
- diff 改到 `.github/sensitive-paths.txt` 里的路径时，逐条说明风险。
- 新增迁移有 `tests/test_migrations.py` 覆盖，旧数据库能升级。
- 测试用 `tests/fake_llm.py`，不依赖真实 API key 或网络。

## 不要报
- 只是格式、命名风格、类型检查能发现的问题。
- `lengine/static/dist/`、`package-lock.json`、`fixtures/` 里的生成文件。
- Nit 每次最多 5 条。

## 每条发现的格式
写明 `file:line`、会出什么错（触发条件 → 结果）、怎么修。说不出具体触发条件的，不要报成 Important。
