# 安全说明

- **不要把 `config.yaml` 提交到仓库**：它包含超星账号、密码和 LLM API Key 明文。
  本仓库的 `.gitignore` 已忽略它；新机器请复制 `config.example.yaml` 后自行填写。
- 敏感值优先使用环境变量（例如 `DEEPSEEK_API_KEY`、`DSH_LLM_API_KEY`），
  而不是写进配置文件。
- 浏览器登录态、cookie、`data/`、`logs/`、`outputs/` 都不要提交。
- 如果发现安全问题，请不要在公开 issue 里贴凭据，直接联系维护者。
