# 一条命令运行 PDF 批量流程

支持 Linux / WSL。TXT 每行一个 DOI；CSV/TSV 必须有 DOI 列。XLSX 请先另存为 CSV。

也支持 OpenAlex 风格 JSONL：逐行读取 `doi` 或 `ids.doi`，规范化后去重，无 DOI 的记录跳过并显示数量。大文件不会整体载入内存。文件必须先复制或生成完毕；损坏 JSON 或读取期间变化会终止启动，避免下载不完整清单。续跑须使用相同 DOI 集合及顺序；任务目录内的 `input_dois.txt` 是已固定的清单。

安装（新机器创建独立 Python 环境后）：

```bash
python -m pip install -c requirements-tested.txt .
sudo apt-get install poppler-utils tesseract-ocr
```

单篇直接运行 `paperman-run --doi 10.1038/s41467-018-03207-x --output ~/papers/single --pdf-only`。批量时用文件路径替代 `--doi 编号`。每批使用独立任务目录。

如需付费辅助核验，先在仓库根目录运行 `python scripts/configure_deepseek.py`，凭据只保存在用户配置目录。启用后，疑难候选的书目信息和提取的前两页文字可能发送给 DeepSeek。以下示例同时启用 OCR 和 API。

```bash
paperman-run /path/to/dois.txt --output /path/to/tasks/batch01 --workers 4 --ocr --identity-api
```

流程：标准元数据获取 → 按配置的来源顺序尝试 PDF → 身份核验 → 疑难候选的前两页 OCR → 仍不确定时 DeepSeek → 跨 DOI 文件哈希检查 → 仅导出已核验 PDF。每个候选失败后继续后续来源。API 核验会收费；不带 --identity-api 则不启用该选项。OCR 是本地文字识别，不是视觉模型读取 PDF。

JSONL 会在元数据缓存目录建立可复用 SQLite 索引，只存元数据，不存 PDF。标题、作者和年份齐全时直接复用，缺项时再查询在线元数据；已有缓存优先保留并补齐缺项。输入中的 `pdf_url` 和标为开放的落地页链接作为 `open_access` 来源，默认顺序是 **open_access → arXiv → PMC → Sci-Hub → 出版社 → arXiv 标题检索**。开放链接最多检查四个入口和有限的页面 PDF 候选，均须通过原有文章身份核验；不会因为链接标为 OA 就直接计入成功。需要 JavaScript 或验证的仓库仍可能获取失败，随后继续完整来源链。

恢复时原 JSONL 未变可直接复用索引。换机可带上 JSONL 重建；TXT 续跑仅在 `input_metadata.json` 指向的索引仍可访问时自动复用，否则使用原有在线/缓存路径。私人缓存不应提交 GitHub。

所有 worker 共享该任务的临时来源状态，按“主机＋应用代理线路”区分。连续三次连接异常、5xx 或验证页会暂停该主机，429 则立即暂停；初始暂停 120 秒并遵守 `Retry-After`。普通 404 或不含验证页的 403 不触发暂停。到期仅一个请求探测恢复，失败会延长暂停。此机制减少无效等待，不解决网站权限或人机验证；系统 VPN 出口变化无法仅靠代理配置键识别。

因暂停而未成功的 DOI 会记录 `deferred_pending` 和 `retry_after`，等待期间先处理其他 DOI，到期再尝试完整流程；默认最多额外补跑两次（`--deferred-retries 2`）。仍未恢复的保留在 `deferred_dois.txt`，不会伪报下载完成。报告中的 `deferred` 表示暂缓；有待核验或错误候选时保留相应身份状态，同时记录暂缓标志。`--cooldown-threshold` 和 `--cooldown-seconds` 可调整阈值及初始暂停秒数。停止后重跑原命令会处理所有未成功项；只补跑暂缓项则在原命令上加 `--retry-deferred`，输入仍使用原完整清单，勿以暂缓清单替换原任务输入。此清单随完整报告刷新，最新状态以逐篇 `result.json` 为准。

输出包括 verified_pdfs/（DOI 命名 PDF、downloaded_dois.txt），report.html，results.csv，summary.json，以及每篇 DOI 的原始状态和隔离候选。任务末尾再次扫描成功文件的哈希，重复组记录到 summary.json。文件哈希不能识别同一论文的不同排版版本。

重复同一条命令即恢复任务：成功且核验通过的文件跳过，其他重新尝试。Ctrl+C 会停止工作进程并保存结果。换一批 DOI 必须换 --output；原任务输入被固定，以防混批。可用 --export-dir 指定正式 PDF 导出目录，恢复时保留已配置位置。每批可以使用不同目录。网页报告可直接复制到其他电脑打开。

可配置 --timeout（每篇总时限，默认900秒）、--retries、--sources 和 --source-budgets。OCR/API 也占用总时限，复杂文件可以调大。凭据不放入任务目录。迁移时还需迁移私人配置、安装环境并验证网络。此入口是 PDF 工作流，不代表 HTML/XML 已有相同获取能力。

实时 `summary.json` 与终端进度每轮更新后等待 5 秒；完整 `report.html` 和 `results.csv` 默认每 300 秒生成一次，可通过 `--report-interval` 调整，停止或结束时强制更新。因文件读写耗时，实际间隔可能更长。运行中的网页可能比终端进度滞后，查看实时数量请读 `summary.json`。

任务启动时读取已有结果建立内存索引；每个 worker 写入独立的本轮变化日志，主进程只读取新增事件。重试会替换该 DOI 的旧状态，不会重复累加。每篇 `result.json` 仍是真实状态来源：恢复和结束时从它重新核对，事件日志不作为唯一存档，也不需要手动迁移内存索引。

已核验 PDF 的导出和 DOI 清单采用同一把共享锁；正常新增时只追加新 DOI，不逐篇扫描整个 PDF 目录。恢复、结束或检测到上次导出未完成时重新扫描重建清单。运行中清单按新增顺序记录，全量核对时排序。身份核验、文件冲突检查及结束时的跨 DOI 文件哈希检查保留。运行期间不要手工修改任务记录或导出目录；外部修改应在停止后通过恢复/核对同步。

此前 download/ 下的 community_*.py、identity_* 脚本保留作为历史批次记录，新批次统一用 paperman-run。尚未确认的历史隔离文件不会仅因安装新版就自动计为成功。

## 本机下载并同步到服务器

如需本机不保存 PDF，可把任务和导出目录一起放到 SSHFS。安装 `sshfs` 后运行仓库中的统一挂载启动脚本：

```bash
PAPERMAN_RUN=/path/to/venv/bin/paperman-run bash scripts/remote_storage.sh \
  /path/to/works.jsonl user@server papers/batch01 /path/to/mountpoint 2
```

服务器目录可使用登录用户家目录下的相对路径。脚本在终端完成 SSH 认证，挂载失败或挂载到其他来源时拒绝启动；检查写入、重命名和锁后，使用原有完整 workflow 下载。`task/`、`pdfs/` 和 `tmp/` 都在服务器，本机保留程序、输入文件和元数据缓存。运行期间不要卸载挂载点；连接中断会影响任务读写，恢复后重新运行原命令。SSHFS 会增加大量小文件读写的开销，因此大批次可能比服务器本地运行更慢。此方式不会自动启用 OCR/LLM。

首次 SSH 认证后，脚本通过 ControlMaster 复用同一连接，先检查 SFTP，再启动 SSHFS，避免为挂载再次输入密码。检查失败时不启动下载；诊断日志路径会打印在终端，日志和控制 socket 保存在本机 `/tmp/paperman-ssh.*`，不保存密码或 PDF。网络切换导致 SSH 会话失效后，密码登录无法保证自动重连，需要恢复网络并重新登录；脚本不会在后台无限等待密码。

下载请求使用运行 Paperman 的本机网络；服务器只接收已核验导出的 PDF。先用 SSH 登录服务器，核对首次连接的主机指纹，并确认目标目录和剩余空间。两端都需要安装 `rsync`；在本机执行同步命令，密码在终端输入。不要把服务器密码写入脚本。

```bash
paperman-run /path/to/works.jsonl --output /path/to/task --export-dir /path/to/pdfs --pdf-only --workers 2 --network-mode direct
rsync -rtvh --partial --partial-dir=.rsync-partial --info=progress2 \
  --include='*.pdf' --exclude='*' -e 'ssh -p 22' \
  /path/to/pdfs/ user@server:/absolute/remote/pdf-directory/
```

目标目录需提前创建。下载过程中可在另一个终端同步已完成的 PDF；每次同步只处理当时已有文件，下载结束后应再同步一次。默认不会删除服务器文件，本地文件也会保留。同一命令可重复执行，通常只传新增或变更文件；必要时加 `--checksum --dry-run` 核对远端内容。PDF 命名沿用 DOI 规则，任务目录中的报告与断点留在本机，迁移整个下载任务时还需复制任务目录。

## 日期文件夹只放 PDF

SSHFS 任务恢复时自动识别挂载及其仍有效的 SSH ControlMaster 会话，通过 SSH 在服务器执行标准库 Python 3 核验（服务器需 Python 3.9+）。服务器集中读取已有结果，对成功 PDF 和导出副本计算 SHA-256，并检查当前身份核验版本、身份记录及本机元数据目标是否一致；硬链接只读一次内容。哈希冲突或跨 DOI 重复会阻止快速恢复，避免把错误文件当成成功。缺失文件或过期身份记录回到常规核验/修复路径。

每次启动都重新核验，只有本次核验确认完整且已导出的文件才从工作队列中跳过。本机临时缓存仅含状态元数据，不含 PDF；快照绑定任务、导出目录及本轮 ID，不跨重启复用。已确认成功的条目不再逐篇回读 PDF、重写结果或争用导出锁。服务器同时重建 DOI 清单；结束时也在服务器复核哈希，避免把全部 PDF 通过 SSHFS 拉回本机。恢复期间 `summary.json` 显示 `state: recovering`，计数注明来自上一轮；完成后切为 `running`，`recovery.json` 记录核验数量和耗时。

恢复队列按最多四篇首次尝试、再一篇历史失败交错处理，历史失败不会被永久跳过。到期的暂缓重试仍按原机制执行。运行期间不要手工替换或修改任务/PDF 文件；外部修改应停机后再恢复核验。SSH 会话失效仍需重新登录，程序不会落到本机目录继续保存 PDF。普通本地磁盘任务保留原恢复方式。

使用 `--output /path/to/2026-11-10_task --export-dir /path/to/2026-11-10 --pdf-only`，即可将状态、报告、DOI 清单放在任务目录，将日期目录限定为 PDF。恢复时复用任务目录，不要把日期 PDF 目录作为 --output。

## 按服务选择网络

普通 Wi-Fi、不使用应用代理时，可以直接运行：

```bash
paperman-run /path/to/dois.txt --output /path/to/tasks/wifi01 --workers 2 --network-mode direct
```

`--network-mode direct` 为该任务生成直连配置，忽略原配置中的代理和主机分流，并清除子进程的环境代理与 Sci-Hub 独立代理；不修改用户私人配置，不关闭操作系统 VPN。如果校园 VPN 仍开启，直连请求仍可能经过校园出口。默认 `configured` 保留现有行为。保持正式默认时限、保留任务目录与断点文件，重复原命令即可跳过核验成功文件并重试其他项。

先用低并发观察正式预算下的实际成功率。验证页不能靠延长下载超时解决；自动暂停状态由同一任务的 worker 共享，不跨任务共享。也可通过 `--sources open_access,arxiv,pmc,publisher,arxiv_title` 手动暂时跳过 Sci-Hub，恢复后再用默认来源顺序补跑同一任务。此选项不改变默认完整来源链。

`PAPERMAN_CONFIG` 指向本机私人 INI 配置。默认线路仍由 `[settings]` 的 `proxy_mode` 和 `proxy` 决定；可选 `[routes]` 按精确主机名覆盖为 `direct` 或 `proxy`：

```ini
[settings]
proxy_mode = auto
proxy = http://127.0.0.1:7890

[routes]
api.crossref.org = direct
www.ncbi.nlm.nih.gov = direct
pmc.ncbi.nlm.nih.gov = direct
```

`proxy` 规则使用同一个 `settings.proxy`；即使默认 `proxy_mode=direct`，也可以单独让某个主机走代理。规则同样作用于 PMC 流式传输和 API 限速请求。一次请求的重定向链保持最初选定线路；主机名不支持通配符，显式传入单次请求的 proxies 参数优先。

`examples/network-campus.example.ini` 和 `examples/network-wifi.example.ini` 是小样本测试后整理的起点，不是所有网络的通用最佳配置。先复制到私人配置目录，再把代理地址改成运行环境实际可达的地址；WSL 的 `127.0.0.1` 未必指向 Windows 代理。

Sci-Hub 模块保留原来的独立策略：默认先直连，再尝试 `PAPERMAN_SCIHUB_PROXY` 指定的代理。仅设置全局 `settings.proxy` 不会自动启用它的代理回退；如需完全直连，应清除这个环境变量。按实际请求日志判断下载走了哪条线路，不要只看是否打开了代理软件。

## 慢文件恢复与网络诊断

正式默认预算是每篇 900 秒，来源预算为输入开放链接 60、arXiv 30、PMC 600、Sci-Hub 45、出版社 90、arXiv 标题回退 120 秒。短时实验可以降低预算，但其失败率不能当作正式默认配置的失败率。PMC 的 `.pmc-*.part` 和相邻 JSON 是断点记录，应保留；重新运行同一任务时，服务器支持并且校验条件满足才会续传，最终仍需完整性与文章身份核验。

每篇 `attempts/*/requests.jsonl` 记录请求线路、HTTP 状态、网络异常、验证页和耗时，查询参数与代理凭据不写入日志。`stages.jsonl` 记录元数据获取、来源预算、限流等待、传输进度和核验。流式请求只记录响应头，不为诊断而读取整份 PDF。请求耗时不等同于 TCP 或 TLS 单独耗时；连接阶段细分需要另行测量。

可用 `PAPERMAN_CACHE_DIR=/path/to/cache` 隔离元数据与身份哈希缓存。常规续跑应复用缓存；研究 Crossref 是否受网络影响时，应为每个条件使用新的缓存和任务目录，避免把缓存命中计为 API 请求成功。
