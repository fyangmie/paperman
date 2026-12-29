# Paperman：可迁移的文献采集分支

本分支仓库：[fyangmie/paperman](https://github.com/fyangmie/paperman)。

基于 [laq12345/paperman](https://github.com/laq12345/paperman) 的社区修改版本，保留原作者署名和 MIT 许可。上游基线为提交 a8df113；本分支增加网络诊断、批次记录、HTML/XML 采集和迁移支持，不是上游官方发布。

## 第一次使用

只下载 PDF 时，按下面三步操作即可。默认保存在运行命令的电脑上，无需配置服务器或模型密钥。要直接保存到服务器，请完成第 1 步，再看[服务器存储说明](docs/UNIFIED_WORKFLOW.md#本机下载并同步到服务器)。

### 1. 安装一次

支持 Python 3.11+，批量进程控制面向 Linux / Windows WSL。当前本机验证环境为 Linux Python 3.12；原生 Windows 批量控制尚未支持。

```bash
cd ~
python3 --version
git clone https://github.com/fyangmie/paperman.git
cd paperman
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -c requirements-tested.txt .
paperman-doctor
```

如果 Ubuntu 提示缺少 Git 或 venv，运行 `sudo apt update && sudo apt install git python3-venv`。确认 Python 版本至少为 3.11。

以后重新打开 Linux 或 WSL 终端，只需重新激活环境：

```bash
cd ~/paperman
source .venv/bin/activate
```

### 2. 下载一篇或一批论文

在已激活的环境中任选一种。单篇支持 DOI 或 doi.org 链接。

```bash
paperman-run --doi 10.1038/s41467-018-03207-x --output ~/papers/single --pdf-only
```

批量下载时把 DOI 放进 `~/dois.txt`，每行一个。可以用 `nano ~/dois.txt` 粘贴下列示例，按 Ctrl+O、回车保存，再按 Ctrl+X 退出。

```text
10.1038/s41467-018-03207-x
10.3390/polym12071484
```

CSV、TSV 需要 DOI 列，Excel 可另存为 UTF-8 CSV。也可以直接传入 OpenAlex JSONL。

```bash
paperman-run ~/dois.txt --output ~/papers/batch01 --workers 4 --pdf-only
```

上面两条下载命令选一条即可。换一篇 DOI 时也要换任务目录，例如把 `single` 改成 `single02`。

### 3. 查看进度、取出 PDF 和续跑

以批量示例为例，保留下载终端，另开一个终端查看进度。单篇示例将路径里的 `batch01` 换成 `single`。

```bash
watch -n 10 cat ~/papers/batch01/summary.json
```

在进度窗口按 Ctrl+C 只退出查看。在下载窗口按 Ctrl+C 会停止任务。关闭 WSL 或关机会中断下载。

| 字段或状态 | 含义 |
|---|---|
| `selected` / `saved_pdf_papers` | 本批 DOI 总数 / 已保存篇数 |
| `pending` / `deferred` | 尚未尝试 / 来源暂时不可用，稍后可补跑 |
| `needs_review` / `wrong_pdf` | 需要复核 / 候选文件不匹配 |
| `recovering` / `running` | 正在核验旧文件 / 正在处理队列 |
| `completed` | 队列已处理完，仍可能有未下载的 DOI |

在 WSL 中可运行 `explorer.exe "$(wslpath -w ~/papers/batch01)"` 打开结果文件夹。

- 打开任务目录下的 `verified_pdfs/` 查看 PDF。文件名中的 DOI 斜线替换为 `@`。
- 用浏览器打开 `report.html`，或在 `results.csv` 中查看逐篇来源和失败原因。
- 中断后保留整个任务目录并重跑原命令。换清单时换一个输出目录。书目相同且通过文件核验的成功项会跳过。
- 默认无需模型密钥。可选 OCR、DeepSeek、代理、服务器存储和补下载设置见[统一流程](docs/UNIFIED_WORKFLOW.md)。

## 可选功能：HTML/XML 采集

```bash
python -m paperman.corpus discover --identifiers /absolute/path/dois.txt --config examples/corpus.toml -o /absolute/path/corpus
python -m paperman.corpus fetch --formats html,xml --resume -o /absolute/path/corpus
python -m paperman.corpus report -o /absolute/path/corpus
```

请先按 [迁移与网络配置](docs/MIGRATION.md) 配好新设备。学校 VPN、代理和网站登录是不同层面的状态；可用性需要在目标设备上实测。

## 下载流程

`paperman-run` 默认先尝试输入元数据中的开放链接，再依次尝试 arXiv 编号、PMC、Sci-Hub、出版社，最后按标题检索 arXiv。用 `--sources open_access,arxiv,pmc,publisher,arxiv_title` 可限定来源。普通轮次默认不重复，来源暂停后的补跑由 `--deferred-retries` 控制。

出版社步骤会逐个尝试元数据和模板提供的 PDF 地址，并在失败时解析文章落地页；未知 DOI 前缀也会进入这一兜底流程。没有可解析链接、权限不足或人机验证仍可能导致失败。

HTML/XML 不由 PDF 下载成功自动产生；正文识别、机构访问、API 或仓储资源情况分别记录。具体入口见 [CORPUS.md](CORPUS.md)。

## 记录与复现

- [本轮验收记录](docs/ACCEPTANCE.md)
- [修改范围与已知限制](docs/CHANGES.md)
- [迁移、恢复、代理设置](docs/MIGRATION.md)
- [脚本用途与实验边界](scripts/README.md)
- [上游原始说明](docs/UPSTREAM_README.md)
- [MIT 许可证](LICENSE)

requirements-tested.txt 记录本次验证环境的精确依赖版本，供 pip 约束使用；它不是覆盖所有平台的带哈希锁文件。旧 pixi 配置保留用于上游兼容，尚未重新生成其锁文件；本分支以以上 pip 安装方式为验证入口。

发布代码时保留 LICENSE 和上游来源说明。下载语料、认证配置、浏览器数据和任务日志留在仓库外；本分支不附带个人语料库。

## PMC 流式续传与 arXiv 限流重试

PMC 使用官方开放存储并核对 DOI 与开放状态。PDF 边传边写入 DOI 任务目录下的隐藏 `.pmc-*.part` 文件；中断后，在官方 MD5 或强 ETag 可确认文件身份时发送 Range 续传请求。服务器忽略 Range 时从头写入，避免拼接不同文件。完整文件通过长度、PDF 文件头和官方 MD5（如提供）检查后才改名保存，再进行批量流程的 DOI 核验。不要删除或单独移动部分文件及其同名 JSON；迁移时复制整个任务目录。

连接超时为 10 秒，单次读取无数据超时为 25 秒，连接异常最多尝试三次。各来源墙钟上限仍优先，不会无限等待；未完成部分会保留供下次执行续传。传输字节数和事件记入每次尝试的 `stages.jsonl`。

以下是面向失败清单的专项例子，不改变默认来源顺序：

```bash
PAPERMAN_ARXIV_POLITE=1 paperman-bulk failed-dois.txt \
  --output /absolute/path/pdf-task \
  --export-dir /absolute/path/2026-11-03 \
  --sources pmc,arxiv_title --retries 0 --timeout 2100 \
  --source-budgets '{"pmc":1800,"arxiv_title":180}'
```

`PAPERMAN_ARXIV_POLITE=1` 启用 Linux/WSL 的跨进程 API 锁，正常请求间隔至少 10 秒；429 响应按 Retry-After 退避，最少等待 60 秒，最多额外重试一次。锁和退避状态默认在 `~/.cache/paperman`，可用 `PAPERMAN_ARXIV_RATE_DIR` 指定。并行进程必须共享该目录。来源总时限可能在退避期间结束，下次执行仍遵守保留的退避时间。

导出目录只收录完整且未被判为无效的 PDF。名称中的 DOI 斜杠替换为 `@`，其他不安全字符采用百分号编码。自动更新 `downloaded_dois.txt` 和 `needs_review_dois.txt`；原任务目录保留恢复状态。硬链接可避免同一磁盘重复占用空间，请勿直接改写导出的 PDF 内容。

### 有进展时自动继续续传

`paperman-bulk` 支持 `--progress-rounds 8 --stalled-retries 2`：每篇最多运行八个有独立时限的轮次；部分文件字节增加时自动继续，连续无进展时最多额外尝试两次并退避。默认仍只运行一轮，需显式开启。每轮日志保留在同一尝试目录，调度决定记录于 `continuation.jsonl`。也可通过 `PAPERMAN_PROGRESS_ROUNDS` 和 `PAPERMAN_STALLED_RETRIES` 配置。单轮 `--timeout` 与总轮次数共同约束最坏运行时间。

批处理优先复用已有 DOI 元数据；更新缓存时保留已有而新响应缺失的 PMCID、PMID 与 arXiv 编号。PMCID 查询使用独立的跨进程锁，至少间隔两秒，遇到 429 遵守 Retry-After；该限速不与 arXiv 共用计时器。


## PDF 身份核验（2026-11-10）

正式导出仅包含身份核验通过的 PDF。规则检查前两页（含可能的封面），要求标题与 DOI 或作者共同匹配；全文参考文献中的 DOI 命中不再作为成功依据。不同 DOI 的同哈希文件触发冲突核验。广告、媒体宣传册等链接被过滤，错误候选隔离后继续下一来源。

规则不确定的候选可通过批量参数 `--identity-api` 使用已配置的 DeepSeek，产生 API 费用。默认不调用模型。离线复核脚本 `download/identity_api_batch.py --max-calls N` 是本次工作区工具，有显式调用上限；不在本仓库发行包中。API 仅接收目标元数据和前两页提取文字，结果按文件哈希、目标元数据、提示版本、模型与接口地址缓存；标题、作者与引文必须能在输入中找到。无文本、解析错误、API 错误或证据不足保持待核验，不自动视为成功。`--ocr` 可启用本地 OCR。身份匹配不能保证每一页都有可见正文。

任务目录 `identity_candidates` 保存不通过的候选。待核验不会阻止后续重试，也不会导出到正式 PDF 目录。模型辅助通过是身份核验，不等于人工审查全文或判断文献是否符合研究纳入标准。
