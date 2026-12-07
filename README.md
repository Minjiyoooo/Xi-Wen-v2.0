# 析文 · XiWen

> 文档智能分析 Agent —— 上传文档库，自动生成摘要与关键词，并基于文档内容进行可溯源的智能问答。

析文是一个本地运行的 AI 文档分析应用。它会把用户上传的 PDF、Word、TXT、Markdown 解析、分块并建立索引，通过 **DeepSeek `deepseek-flash`** 生成结构化分析；问答时由 Agent 自主调用检索/阅读/分析工具，流式作答，并用 `[S1]` 这样的来源编号标注依据，点击即可核对原文。

---

## 功能一览

- **多文档库管理**：创建、重命名、删除文档库；每个文档库独立存放与索引文档。
- **多格式解析**：支持 `.pdf`、`.docx`、`.doc`、`.txt`、`.md` / `.markdown`。
- **自动摘要与关键词**：一句话概括、200–400 字摘要、加权关键词、关键要点、类别、人物/组织/地点/时间等实体。
- **长文档 Map-Reduce**：超过 6 万字的文档自动分段提炼，再综合生成全文分析。
- **文档库综述**：跨文档归纳核心主题、共同发现、差异与建议追问。
- **可溯源智能问答**：混合检索（BM25 + 向量）+ Agent 工具调用；回答带 `[S#]` 引用，来源卡片可展开并定位原文片段。
- **流式输出**：SSE 实时推送思考状态、工具调用、回答内容与参考来源；支持中途停止。
- **文档级分析面板**：查看摘要、关键词、要点、实体与文档元信息，支持重新分析。
- **后台处理**：上传后解析、分块、向量化在后台进行，前端实时轮询进度。
- **嵌入模型可升级**：内置离线哈希向量；配置 BGE-M3 API Key 后可切换语义向量，并一键重建已有索引。
- **响应式界面**：桌面三栏布局，平板/手机自适应抽屉与浮层。

---

## 快速开始

### 1. 环境要求

- Python **3.10+**（在 Python 3.12 + Windows 11 上完成联调）
- 可访问 DeepSeek API 的网络
- Windows 上解析旧版 `.doc` 需要本机安装 **Microsoft Word / WPS / LibreOffice** 之一
  （`.docx`、`.pdf`、`.txt`、`.md` 不需要任何额外软件）

### 2. 安装依赖

```bash
pip install -r requirements.txt
```

或使用你的 conda 环境：

```bash
conda activate analysis_docs
pip install -r requirements.txt
```

### 3. 配置 `.env`

```bash
cp .envexample .env
```

至少要填写 DeepSeek API Key：

```dotenv
DEEPSEEK_API_KEY="sk-..."
DEEPSEEK_MODEL="deepseek-flash"
DEEPSEEK_BASE_URL="https://api.deepseek.com"
```

> `.env` 已加入 `.gitignore`，不会提交到版本库。

### 4. 启动

```bash
python main.py
```

打开 <http://127.0.0.1:8000>。  
接口文档：<http://127.0.0.1:8000/docs>。

### 5. 使用

1. 在左侧选择或新建文档库，拖拽/点击上传文档。
2. 等待文档状态变为「已就绪」。
3. 点击文档查看洞察面板，点击「生成摘要」；或进入「文库概览」生成整库综述。
4. 在中间对话框提问。可以勾选文档限定问答范围；不勾选则使用当前文档库全部已就绪文档。
5. 回答中的 `[S1]`、`[S2]` 来源编号可点击，右侧会打开对应文档并展示引用片段。

---

## BGE-M3 语义检索（可选，推荐）

当前版本在没有嵌入 API Key 时，会自动使用 **内置离线哈希向量 + BM25** 的混合检索。离线向量只能捕捉字面层面的相似性；要获得更好的语义检索效果，建议接入 BGE-M3。

析文支持任意 **OpenAI 兼容 `/embeddings` 接口**，默认按硅基流动（SiliconFlow）的 BGE-M3 配置：

```dotenv
EMBEDDING_PROVIDER="auto"          # auto / api / local
EMBEDDING_API_KEY="sk-..."         # 硅基流动或其他兼容服务的 Key
EMBEDDING_BASE_URL="https://api.siliconflow.cn/v1"
EMBEDDING_MODEL="BAAI/bge-m3"
```

也可以使用别名环境变量：`BGE_M3_API_KEY`、`SILICONFLOW_API_KEY`。

配置后：

1. 重启服务；
2. 左下角会出现「重建语义索引（N 篇）」按钮，点击后自动重新向量化已有文档；
3. 或调用接口：

```bash
curl -X POST http://127.0.0.1:8000/api/reindex \
  -H "Content-Type: application/json" \
  -d "{}"
```

重建只重新计算向量，不会重新解析原文。不同嵌入模型生成的向量不会混用：索引模型不一致的文档会自动降级为关键词检索，并在界面提示重建。

---

## 项目结构

```text
Real_Analysis_Docs/
├── main.py                   # 启动入口（uvicorn）
├── config.py                 # 环境变量、路径、分块/检索/Agent 参数
├── .env / .envexample        # 本地配置（.env 不入库）
├── requirements.txt
│
├── LLM/                      # 大模型与 Agent
│   ├── client.py             # DeepSeek OpenAI 兼容客户端：重试、流式、JSON、工具调用
│   ├── prompts.py            # Agent / 摘要 / 文库综述 提示词
│   ├── analyzer.py           # 单次分析 & Map-Reduce 长文档分析
│   └── agent.py              # ReAct 风格工具循环、SSE 事件、引用编号
│
├── RAG/                      # 文档检索增强
│   ├── loader.py             # PDF / DOCX / DOC / TXT / MD 解析
│   ├── embeddings.py         # BGE-M3 API 嵌入 + 离线哈希嵌入
│   ├── retriever.py          # BM25 + 向量 + RRF 混合检索
│   ├── ingest.py             # 解析 → 分块 → 向量化 → 索引流水线
│   └── store.py              # 文档库/文档元数据注册表（原子 JSON）
│
├── chunks/                   # 分块与持久化
│   ├── splitter.py           # 800 字 / 120 字重叠的递归分块
│   └── store.py              # 分块 JSONL、NumPy 向量读写与缓存
│
├── Tools/                    # Agent 工具
│   ├── base.py               # 工具上下文、来源登记
│   ├── search_tools.py       # search_documents
│   ├── document_tools.py     # list/read/stats/analyze_document/analyze_library
│   ├── registry.py           # 工具注册与执行
│   └── analysis_service.py   # 摘要/关键词/文库综述服务与缓存
│
├── server/                   # FastAPI 服务
│   ├── app.py                # 应用装配、启动状态校正、静态站点挂载
│   ├── routes.py             # REST API 与 SSE 对话
│   └── schemas.py            # 请求模型
│
├── web/                      # 前端（无需 Node 构建）
│   ├── index.html
│   ├── style.css
│   ├── app.js
│   ├── favicon.svg
│   └── vendor/               # marked + DOMPurify（本地化，离线可用）
│
└── data/                     # 运行时数据（已 gitignore）
    ├── registry.json          # 文库/文档元数据
    ├── uploads/<library_id>/  # 原始文件
    ├── extracted/<doc_id>.txt # 提取出的正文
    ├── chunks/<doc_id>.jsonl  # 分块
    ├── vectors/<doc_id>.npy   # 文档分块向量
    └── analyses/              # 文档分析与文库综述缓存
```

---

## 技术设计

### 文档解析

| 格式 | 方案 |
| --- | --- |
| PDF | `pypdf` 逐页提取，保留页码映射；扫描件无文本时给出提示 |
| DOCX | `python-docx`，保留标题层级，按顺序提取段落与表格 |
| DOC | Word/WPS COM 自动转 DOCX → 解析；失败时回退 LibreOffice / antiword；仍失败会提示另存为 `.docx` |
| TXT | 自动检测 UTF-8 / GB18030 / Big5 等编码 |
| MD | 原样解析，保留 Markdown 标题供分块元数据使用 |

### 分块

- 按段落、句末标点递归切分，目标 **800 字/块**、**120 字重叠**（可在 `.env` 调整）。
- 每个块保留字符偏移、页码（PDF）、最近的 Markdown 标题路径。
- 偏移量可用于来源定位与片段回显。

### 混合检索

1. **BM25**：中文二元组 + 英文单词，适合精确术语/数字。
2. **向量检索**：BGE-M3（API）或离线哈希向量；按文档记录嵌入模型，避免混用。
3. **RRF 融合**：默认 BM25 权重 0.45、向量权重 0.55，取 Top-K。
4. **范围过滤**：始终限定在当前文档库与选中文档范围内。

### Agent

- DeepSeek Function Calling，最多 6 轮工具调用（可配置）。
- 工具：`search_documents`、`read_document`、`list_documents`、`document_stats`、`analyze_document`、`analyze_library`。
- 检索/阅读工具会为片段分配 `[S#]` 来源编号，Agent 被要求引用编号；服务端汇总来源并随 SSE 下发。
- 深度思考模式下，工具轮次会把 `reasoning_content` 原样回传给 DeepSeek（其 API 要求）。
- 前端消费 SSE：`status` / `tool_start` / `tool_end` / `delta` / `reset` / `sources` / `done` / `error`。

### 摘要与关键词

- JSON 模式 + 严格结构约束，输出：一句话概括、摘要、加权关键词、关键要点、类别、实体。
- 文档 ≤ 6 万字：单次全文分析；更长文档：分段并行提炼 + 综合归纳。
- 分析结果缓存在 `data/analyses/`，可强制重新生成。
- 文库综述基于各文档摘要/快速摘要汇总生成，并检测资料是否已更新（stale）。

---

## 主要配置项

完整配置见 `config.py`。常用项：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | — | **必填**，DeepSeek API Key |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 对话/分析模型 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容地址 |
| `DEEPSEEK_THINKING` | `enabled` | `enabled` / `disabled` |
| `DEEPSEEK_EFFORT` | 服务端默认 | 可选 `low` / `high` / `max` |
| `EMBEDDING_PROVIDER` | `auto` | `auto` / `api` / `local` |
| `EMBEDDING_API_KEY` | — | 嵌入服务 Key；不填则用离线向量 |
| `EMBEDDING_BASE_URL` | `https://api.siliconflow.cn/v1` | OpenAI 兼容 embeddings 地址 |
| `EMBEDDING_MODEL` | `BAAI/bge-m3` | 嵌入模型名 |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `800` / `120` | 分块大小/重叠（字符） |
| `RETRIEVAL_TOP_K` | `6` | 默认返回片段数 |
| `AGENT_MAX_ROUNDS` | `6` | Agent 最大工具轮数 |
| `UPLOAD_MAX_MB` | `50` | 单文件上限 |
| `UPLOAD_MAX_FILES` | `10` | 单次上传文件上限 |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | 服务地址 |
| `DEBUG` | `false` | `true` 时 uvicorn 热重载 |

如需局域网访问，将 `HOST` 设为 `0.0.0.0`；应用默认无鉴权，请勿直接暴露到公网。

---

## API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 模型/嵌入/统计状态 |
| GET / POST | `/api/libraries` | 文库列表 / 新建 |
| PATCH / DELETE | `/api/libraries/{id}` | 重命名 / 删除（至少保留一个） |
| GET | `/api/libraries/{id}/documents` | 文档列表与统计 |
| POST | `/api/libraries/{id}/documents` | 多文件上传（multipart `files`） |
| GET / DELETE | `/api/documents/{id}` | 文档详情 / 删除 |
| GET | `/api/documents/{id}/file` | 下载原文件 |
| GET | `/api/documents/{id}/chunks[/{index}]` | 分块列表 / 单个分块 |
| POST / GET | `/api/documents/{id}/analyze` · `/analysis` | 生成 / 查询文档分析 |
| POST / GET | `/api/libraries/{id}/analysis` | 生成 / 查询文库综述 |
| POST | `/api/search` | 混合检索调试接口 |
| POST | `/api/reindex` | 重建语义索引 |
| POST | `/api/chat/stream` | Agent 对话（SSE） |

对话示例：

```bash
curl -N -X POST http://127.0.0.1:8000/api/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message":"总结文档库的核心内容","library_id":"<library_id>","history":[]}'
```

---

## 已知边界与说明

- **扫描版 PDF 不做 OCR**：若 PDF 页面没有文本层，会提示未提取到文本；需要先 OCR。
- **旧版 `.doc`** 依赖本机 Word/WPS/LibreOffice 转换；生产环境建议统一转存 `.docx`。
- 离线哈希向量只适合字面相似检索，语义能力有限；推荐配置 BGE-M3。
- 文档库注册表为单进程 JSON 存储；请以**单 worker** 运行（默认 `uvicorn` 单进程）。如需多实例部署，应替换为数据库与外部向量库。
- 应用为本地单用户设计，**没有登录鉴权**；请仅在本机或可信内网使用。
- 文档内容与提问会发送给 DeepSeek；启用 BGE-M3 时，分块文本会发送给嵌入服务。请根据数据敏感程度自行评估。
- 删除文档库/文档会同时删除原始文件、分块、向量和分析缓存，不可撤销。

---

## 故障排查

| 问题 | 处理 |
| --- | --- |
| 健康状态显示「未配置 API Key」 | 检查 `.env` 中 `DEEPSEEK_API_KEY`，重启服务 |
| 401 / 402 | Key 无效 / 余额不足，见服务端日志 |
| 文档一直停留在处理中 | 查看该文档的 `error`；服务重启会中断的任务会被标记失败 |
| 语义检索不可用 / 提示重建索引 | 嵌入模型变化（如刚配置 BGE-M3），点击「重建语义索引」 |
| `.doc` 解析失败 | 安装 Word/WPS/LibreOffice，或将文件另存为 `.docx` |
| 扫描 PDF 无内容 | 先做 OCR，或上传可复制文本的 PDF |
| 端口被占用 | 修改 `.env` 中 `PORT` |

清空所有本地数据：停止服务后删除 `data/` 目录，下次启动会自动重建默认文档库。

---

## 已验证场景

- 上传并解析 `.md`、GB18030 编码 `.txt`、`.docx`（含表格）、旧版 `.doc`、`.pdf`。
- 生成文档摘要、加权关键词、关键要点与实体；生成文库综述。
- Agent 多轮工具调用、流式回答、来源编号与 `reset` 事件。
- 选中文档的限定问答与 `analyze_document` 工具。
- 多轮对话（历史消息 + 思考模式）。
- 重建索引、文库 CRUD、重复文件检测。
- 桌面 / 移动端界面；无浏览器控制台错误。
