# 超星学习通 · 作业自动化（Chaoxing Homework Assistant）

> 一个本地运行的超星学习通桌面自动化工具：扫描作业、识别形式、生成答案、
> 回填网页、确认提交、下载报告资料 / 上传报告，并用 Windows 通知提醒截止时间。
>
> **非官方项目**，与超星学习通无关。请先阅读下面的免责声明。

## ⚠️ 免责声明

- 本项目用于**个人学习工作流自动化**。使用前请确认符合你所在学校、
  课程和超星平台的服务条款；是否允许自动作答、自动提交由你自行判断。
- 自动提交/截止前自动提交属于**不可逆操作**，可能覆盖已有作答或产生重复提交。
  默认示例配置关闭了自动提交相关功能；开启前请先用无关紧要的任务验证。
- 作者不对账号风险、成绩后果、平台封禁或学术规范问题负责。
  **请勿将本项目用于作弊或违反学术诚信的用途。**

## 功能

| 模块 | 能力 |
|---|---|
| 登录 | 自动/半自动/手动登录，人工过验证码，登录态持久化 |
| 扫描 | 遍历课程，抓取作业与考试、截止时间、状态；支持周期自动刷新 |
| 识别 | 按标题/题干/页面控件识别：选择、填空、判断、简答、混合、考试、实验报告、上传 |
| 作答 | OpenAI 兼容 LLM 生成答案；答案净化、判断题解析、复答校验、二轮补答 |
| 核对 | 逐题核对（图片题含原图 + OCR + 题干 + 答案），可导出 HTML 核对单 |
| 回填/提交 | 回填超星答题页、保存草稿、提交（默认需人工确认）；结果读回校验 |
| 报告类 | **只做资料进出**：双击任务 → 下载课程资料 / 查看网页 / 上传已完成的报告；不生成报告 |
| 提醒 | 截止前多次 Windows 通知、新任务提醒、免打扰时段 |
| 状态监视 | 提交后递进确认、临期跟随、周期全量刷新 |
| 截止前自动提交 | **可选、默认示例关闭**：只对未开始的在线题，在截止前限时自动完成并提交；开工前复核平台状态、数据新鲜度、LLM 可用性，失败按条件重试 |
| 工程 | PySide6 桌面端；后端可无 Qt 运行；29 个插件、扩展点注册；105 个离线测试 |

## 环境

- Windows 10/11
- Python **3.10**
- Chromium（由 Playwright 安装）

## 安装

```bat
python -m pip install -r requirements.txt
python -m playwright install chromium
```

或双击 `安装依赖.bat`。

## 配置

1. 复制示例配置：

   ```bat
   copy config.example.yaml config.yaml
   ```

2. 至少填写：
   - `account.username` / `account.password`：超星账号；
   - `llm.base_url` / `llm.api_key` / `llm.model`：OpenAI 兼容接口。

   更安全的做法：`llm.api_key` 留空，把密钥放进环境变量
   （例如 `DEEPSEEK_API_KEY`），并在 `llm.fallback[].api_key_env` 里声明变量名。

3. `config.yaml` 已被 `.gitignore` 忽略，**不要提交**。

## 运行

```bat
启动.bat
```

或：

```bat
python main.py
```

首次启动会尝试自动登录并扫描。主界面是任务列表；选中任务后按
**「下一步 ▶」**（或双击，按设置）执行当前阶段。

### 报告类任务

报告类（实验报告 / 上传文件）不再由本程序生成报告：

1. 双击任务 → 详情窗；
2. **下载资料**：把课程『资料』栏下载到 `data/course_files`（保留目录结构）；
3. 把资料交给你的写作工具/LLM 完成报告；
4. **上传报告**：选择文件，或直接拖入上传面板，确认后提交。

### 截止前自动提交（可选）

示例配置里 `rescue.enabled: false`。了解风险并确认要使用后，在
`config.yaml` 打开：

```yaml
rescue:
  enabled: true
  dry_run: true    # 建议先只提醒、不提交
```

设置界面（设置 → 提醒与监视）也可以开关。触发条件、数据新鲜度、平台状态
复核、重试和超时都有硬约束，详见 `plugins/rescue/service.py` 顶部注释。

### 无界面后端

```bat
python -m backend check
python -m backend tasks
python -m backend scan
python -m backend classify
python -m backend oneclick TASK_ID
```

## 测试

```bat
python tools\run_all_tests.py
python tools\run_all_tests.py --only report
```

105 个独立测试文件，覆盖 UI 契约、后端 API、作答/回填/提交、报告链路、
临期自动提交、数据安全与崩溃观测。

## 目录结构

```
main.py / bootstrap.py      入口与启动装配
backend/                    无 Qt 后端：Backend 组装 / HomeworkAPI / 事件流
kernel/                     插件宿主：PluginApp / EventBus / Registry / JobQueue / DB
plugins/                    29 个业务插件（登录、扫描、作答、回填、报告、提醒、自动提交…）
ui/                         PySide6 桌面端（主窗口 / 设置 / 详情 / 上传）
tests/                      离线测试（不联网、不登录）
tools/                      体检、重启、截图、测试运行器
experiments/builtin/        实验定义 YAML（历史能力，报告类默认不再使用）
config/                     Prompt 模板、报告模板目录说明
config.example.yaml         配置模板
```

## 已知限制

- 超星页面结构变化可能导致扫描/回填失效；选择器可在「设置 → 高级」调整。
- 自动提交依赖浏览器会话与网络，遇到验证码会停下等待人工处理。
- 报告类只下载课程『资料』栏；作业附件请在「查看网页」里下载。
- 本项目没有针对你的账号/课程做过端到端验收，首次使用请用小任务验证。

## 许可证

[MIT](LICENSE)
