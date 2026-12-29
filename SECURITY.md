# 安全策略

## 报告漏洞

请不要公开开 issue。请通过本仓库 **Security → Report a vulnerability** 提交私密报告（GitHub Security Advisory），
或直接联系仓库所有者（GitHub 主页）。收到后会尽快确认并在修复后公开说明。

## 范围

本仓库是星耀榜：GitHub 仓库每日快照、增长榜与静态站点（SQLite 仅作可重建缓存）。重点关注：

- `star_pulse/` 采集、渲染、站点脚本与 `tests/`
- GitHub Actions 工作流（`daily.yml`、`weekly.yml`）的权限与 secrets 使用
- 静态页面前端脚本（看板 / 卡库图鉴 / 数据实验室 / 周报）的注入 / XSS
- 提交进仓库的凭据、Token 或个人信息泄露
- 依赖供应链与 GitHub Actions 工作流权限问题

不包含：被收录仓库的内容问题与榜单口径争议（欢迎开 issue 讨论）。

## 已知设计

- 密钥（`GITHUB_TOKEN`、LLM API key 等）只经环境变量或 Actions secrets 注入，不写入仓库；无密钥时自动降级。
- 只访问公开 GitHub API；不采集任何用户数据。
- 站点为纯静态文件，无后端、无统计脚本；快照数据以文本 JSON 提交，SQLite 不提交。
