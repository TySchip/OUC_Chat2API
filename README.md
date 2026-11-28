<div align="center">

# 🌊 OUC Chat2API

**将中国海洋大学 AI 助手的网页对话，适配为本机 OpenAI Chat Completions 兼容接口**

![Windows](https://img.shields.io/badge/平台-Windows-0078D4?logo=windows)
![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-8B5CF6)
![Status](https://img.shields.io/badge/状态-实验性-orange)

</div>

> **个人学习与技术分享项目，非学校官方项目。** 需要自行具备学校 AI 助手的合法使用权限，并能通过校园网或学校官方 VPN 访问。接口、账号权限及使用规则以学校实际情况为准。

> **使用前请注意：** 当前实验版会丢弃客户端发送的 `system` 和 `developer` 指令，改用固定提示词；还会筛掉白名单之外的工具，并在工具提示过长时截断。因此，客户端原有的规则和安全约束可能无法生效，工具调用也可能失败。**不要用于需要依赖系统指令、自动执行敏感操作或生产环境的场景。**

## ✨ 能做什么

| 功能 | 说明 |
| --- | --- |
| 本地接口 | 提供 `/v1/models`、`/v1/chat/completions` 和需要密钥的 `/health` |
| 文本对话 | 支持普通和流式返回，并尝试透传思考内容和用量信息 |
| 工具桥接 | 将模型按提示生成的 XML / DSML 工具格式转换为 `tool_calls`；工具由客户端执行 |
| 登录管理 | 使用独立 Edge / Chrome 窗口，由使用者自行完成学校认证，登录凭证通过 Windows DPAPI 加密保存 |

工具调用是通过提示词模拟的适配，不是学校接口提供的原生 function calling，效果取决于模型输出和客户端实现。不支持图片、附件、Responses API 或旧版 `functions/function_call`。学校端模型、上下文容量和生成参数以实际服务为准。

## 🖼️ 界面示意

![脱敏后的界面示意](assets/example-redacted.png)

图片由原截图经 AI 脱敏重绘，仅供界面示意；其中模型对身份或能力的自述不能作为学校官方信息或功能验收依据。

## 🚀 准备与使用

**环境：** Windows、Python 3.14、Microsoft Edge 或 Google Chrome，以及可正常访问学校 AI 助手的网络与账号。以下命令在 PowerShell 中执行。安装过程不会替你创建学校账号，也不需要向项目作者提供密码或 Cookie。

1. 下载并进入仓库：

   ```powershell
   git clone https://github.com/TySchip/OUC_Chat2API.git
   cd OUC_Chat2API
   py -3.14 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. 创建本地 API Key。下方命令使用系统随机数生成密钥，并只在文件不存在时创建文件；若已经存在，命令会报错并保留原文件：

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; from pathlib import Path; f = Path('OUC-api-key.txt').open('x', encoding='utf-8'); f.write(secrets.token_urlsafe(32)); f.close()"
   ```

   该密钥用于保护本地接口，不是学校密码或 DeepSeek 官方 API Key。需要填入客户端时，在自己的设备上打开 `OUC-api-key.txt` 查看，勿分享或上传。

3. 启动独立登录窗口，并在窗口内**自行**完成学校登录和可能出现的验证：

   ```powershell
   .\.venv\Scripts\python.exe .\ouc_session.py
   ```

   终端显示 `LOGIN_OK` 表示登录态检查通过并已加密保存。登录窗口使用独立浏览器资料，可能需要重新登录。学校登录过期时重新运行此命令；保持专用浏览器开启时，程序会定期尝试同步有效 Cookie，但不能保证永久登录。

4. 启动本地服务，保持该终端窗口运行：

   ```powershell
   .\.venv\Scripts\python.exe .\ouc_api.py --session-file .\school-session.xml
   ```

5. 在支持自定义 OpenAI Chat Completions 接口的客户端中填写：

   | 配置项 | 值 |
   | --- | --- |
   | Base URL | `http://127.0.0.1:8318/v1` |
   | 模型 ID | `ouc-default` |
   | API Key | 上一步在本地生成的密钥 |

   根据客户端设置选择 Chat Completions；如其自动拼接接口路径，不要在 Base URL 后重复填写 `/chat/completions`。停止服务可在运行窗口按 `Ctrl+C`。

## ⚠️ 使用限制与隐私

- 默认只监听 `127.0.0.1`，请勿将服务或登录浏览器的调试端口映射到公网或不可信网络。同一设备上的其他程序仍可能访问本地端口，应在可信设备上使用。
- 学校 Cookie 加密文件与独立浏览器资料中含登录状态；DPAPI 凭证通常只能由创建它的 Windows 用户解密。不要上传 `school-session.xml`、`.browser-profile/`、`browser-session.json`、API Key、日志或浏览器资料。`.gitignore` 只能降低误提交风险，分享前仍须自行检查。
- 每次 API 调用会将对话内容和工具定义发给学校服务；工具调用会由客户端按其权限执行。请确认客户端权限，避免提交不应发送的数据。代理不会替客户端执行工具，也不保证模型遵循工具调用格式。
- 仅转发 `read`、`write`、`edit`、`pwsh`、`glob`、`grep`、`working_directory`、`web_search`、`web_fetch` 工具。指定的工具被过滤时，工具选择会降为自动；长工具提示可能被截断。单次 HTTP 请求体限制为 1 MiB，这不是学校模型的上下文窗口。
- 程序将模型调用串行处理，学校请求至少间隔 5 秒，模型请求至少间隔 30 秒；连接异常后暂停新对话 5 分钟。这些是本地保护措施，不代表学校限制，也不保证避免账号限制。请勿高频、批量调用或无限重试。
- 程序直接调用学校网页接口，多轮历史由客户端提交，不主动保存到学校网页聊天记录。接口改版、学校网络不可达、权限变化或登录过期都可能导致不可用。

## 🧰 常见问题

| 现象 | 检查方向 |
| --- | --- |
| `401 invalid_api_key` | 检查客户端密钥是否与本地 `OUC-api-key.txt` 一致，服务是否已重新启动 |
| `school_session_expired` | 重新运行登录命令，由本人完成学校认证 |
| `upstream_network_error` | 检查校园网或学校官方 VPN；学校入口故障无法由本项目修复 |
| `upstream_connection_closed` / `upstream_cooldown` | 连接被关闭后等待本机冷却结束；错误本身不能证明具体原因 |
| `invalid_tool_response` | 模型生成的工具格式或参数不符合要求；避免无限重试 |
| 无法启动登录窗口 | 确认已安装标准路径的 Edge 或 Chrome，且本机 `9238` 端口未被占用 |

`/health` 会实际访问学校检查登录状态；登录有效不代表对话或工具调用必然成功。`/v1/models` 可用也不代表学校端可用。

## 🧪 验证情况

- 项目所依据的实现曾完成普通短文本对话，以及单个读取工具调用与结果回传；工具由客户端执行。
- 当前版本的 35 项离线回归测试通过，覆盖模拟上游、流式解析、凭证处理和工具校验等。离线测试不代表学校服务持续可用。
- 完整桌面 Agent 的连续读写工作流、长期登录与 Cookie 轮换尚未完成充分的真实环境验收；不同客户端和网络环境的结果可能不同。

## 🙏 来源与许可

- 工具桥与独立浏览器登录思路参考并适配 [yhcps/USTB_Chat2API](https://github.com/yhcps/USTB_Chat2API)，基于 `b626cdee10d30fec5c7a00b0df8ac7987b304c23`。保留上游作者的 [MIT 许可](USTB_Chat2API-LICENSE.txt)，感谢原作者及贡献者。
- 本项目新增内容以 [MIT License](LICENSE) 开源；上游内容仍适用各自的版权及许可。

## 📄 免责声明与版权

本项目仅供学习、交流与技术分享，不属于中国海洋大学或任何模型服务商的官方产品，也不代表其立场。使用者应自行确认具有合法访问权限，遵守适用法律法规及学校和服务提供方的规则，并自行承担使用、配置、数据处理及由此产生的风险和责任。

项目按“现状”提供，不对可用性、准确性、安全性或特定用途作出保证；在适用法律允许的范围内，作者及贡献者不对使用本项目产生的损失承担责任。**不得将本项目用于未经授权的访问、违反服务规则或其他违法行为。**

如权利人认为本仓库内容侵犯其合法权益，请通过本仓库的 [Issues](https://github.com/TySchip/OUC_Chat2API/issues) 联系并说明相关内容；收到通知后将尽快核实并删除相关侵权内容。
