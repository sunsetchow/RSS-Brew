# PRD: RSS-Brew Event Clustering V1（当日轻量事件聚簇）

状态：Design & Implementation Ready  
日期：2026-12-01  
原则：**Additive / Opt-in / Fail-open**——默认关闭不影响现网；启用后任何模型异常均优雅降级透传，不阻断每日摘要生成与发信。

---

## 1. 背景与问题

基于 2026-11-25 至 2026-12-01 的 7 天生产数据实测：
- 现网日均抓取 17–64 篇（均值 ~45 篇），接入 `AIHOT Curated`（~18 篇/天）后总输入规模为 **~60–85 篇/天**，最终进入日报 11–17 条（Deep Set 5 + Other Set 7–12）。
- 现网仅做 URL/GUID 去重与运行内标准化标题完全匹配去重（`core_pipeline.py`），无法识别“不同媒体用不同标题报道同一事件”：
  - 2026-12-01 Other 区中，TechCrunch 与 Bloomberg Tech 重复报道 General Catalyst 向 Aries Global 投资 5 亿美元，占用 2 个版面位。
  - 2026-11-26 Other 区中，TechCrunch 与 Bloomberg Tech 重复报道 1Password 内部系统遭入侵，占用 2 个版面位。
  - 接入中文源 `AIHOT Curated` 后，新增中英文跨语言重复（如 FT 英文与 AIHOT 中文同时报道 OpenAI 融资受阻）。

## 2. 目标与非目标

### V1 目标
1. **当日同事件去重折叠**：将同一日内报道同一具体事件（`SAME_OCCURRENCE`）的多篇文章聚为一个事件簇，只保留 1 篇代表文章进入排名与日报，释放版面槽位与后续深析/全文抓取开销。
2. **跨语言对齐**：原生支持英文源与中文源（如 FT/TechCrunch/Bloomberg 与 AIHOT）之间的同事件识别。
3. **保留多源出处（Also covered by）**：被折叠的同事件文章不丢弃链接，以 `related_coverage` 形式挂载在代表文章下并在日报 Markdown/HTML 中展示。
4. **可开关的多源热度加权**：按独立信源数计算可选热度加分（默认关闭，通过环境变量开启），便于验证效果后再决定是否影响排序。
5. **可审计 & 零阻塞降级**：每次运行输出结构化聚簇报告 `event-clusters.json`；任何 LLM/网络/解析异常自动降级透传原始列表，不阻断流水线。

### V1 非目标（明确延后至 V2）
- 跨日（7–14 天）事件滑动窗口追踪与冷饭过滤（需要标注集校验 `SAME_OCCURRENCE` vs `SAME_STORY` 边界，避免误吞实质新进展）。
- 引入 PostgreSQL、pgvector 或独立 Embedding 服务。
- 将多篇报道重写融合为单篇“事件综述”（V1 保持单篇代表文章 + 关联报道链接，避免破坏现有 Deep Set 全文复评与 `phase_b_analyze` 语义）。

---

## 3. 架构方案

### 3.1 为什么采用 Single-Batch LLM Clustering
日均输入规模 60–85 篇，全部文章的 `(id, source, title, 180-char snippet)` 序列化后仅约 **4K–6K input tokens**。直接复用现网已验证的 ARK 网关（`shared_utils.ark_completion`，`temperature=0`、自动关闭 thinking tokens），**每天仅增加 1 次 LLM 调用**即可一次性完成全局及中英文跨语言聚簇，零新依赖、零存储改造。

### 3.2 流水线挂载位置

```text
core_pipeline (fetch + GUID/URL dedup)
  → phase_rule_filter_score
  → phase_jev_score / phase_model_score   [产出 model-scored-articles.json]
  → [NEW, opt-in] phase_event_cluster     [产出 clustered-articles.json + event-clusters.json]
  → phase_rank_distribute                 [仅对代表文章分配 Deep/Other]
  → [opt-in] phase_deepset_rescore
  → phase_b_analyze
  → digest_writer                         [渲染 Also covered by + Pipeline Status]
  → email_digest
```

挂载在 Phase A 后、`phase_rank_distribute` 前的原因：
1. 每篇文章已有 `rule_score` / `model_score` / `confidence`，代表篇选择有明确分数依据。
2. 折叠在分配前完成：被折叠的重复报道不会占 Deep/Other 坑位，也不会错误消耗落选信源的 `source_cap`，且不浪费 Deep Set 全文抓取和 Phase B 总结 token。
3. `core_pipeline` 与 `processed-index.json` 保持原样：所有原始文章均已入去重索引，次日不会重新拉取被折叠的重复文章。

### 3.3 环境变量开关契约

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `RSS_BREW_EVENT_CLUSTER` | 未设置（关） | 设为 `1` 启用当日事件聚簇（也可由 `run_pipeline_v2.py --enable-event-cluster` 开启） |
| `RSS_BREW_EVENT_CLUSTER_MIN_CONF` | `0.75` | 聚簇最低置信度门槛，低于该值的候选簇自动拆散并记录到 `rejected_clusters` |
| `RSS_BREW_EVENT_HEAT_BONUS` | `0`（关） | 每个额外独立信源的加分步长（如 `0.5`）；`0` 表示仅去重折叠、不改分数 |
| `RSS_BREW_EVENT_HEAT_CAP` | `1.0` | 单事件热度加分上限 |

---

## 4. 聚簇规则与不变量（Precision First）

### 4.1 严格合并边界（仅合并 `SAME_OCCURRENCE`）
- **允许合并**：不同报道描述**同一次具体发生的事实/事件**（同一笔融资、同一次安全事件、同一模型/产品发布、同一项监管/法律动作、同一篇论文/评测结果），含中英文跨语言报道。
- **严禁合并**：
  - `SAME_STORY` / 独立回应或不同主体的后续表态（例如“Anthropic 呼吁立法”与“OpenAI 回应 Anthropic”）。
  - `SAME_TOPIC` / 仅共享公司名或宏观主题的不同事件（例如“Nvidia 调整董事会”与“Nvidia 加强芯片出口追踪”）。
  - `ROUNDUP` / 汇总类周报、播客或链接合集（例如 “Week Progress”、Pluralistic 每日杂谈），禁止将单条新闻并入汇总或将汇总并入单条新闻。

### 4.2 确定性校验与安全护栏
1. **短整数 ID 协议**：喂给 LLM 的每篇文章分配紧凑编号 `1..N`，要求模型只返回编号数组，禁止模型回写 URL（防止 URL 幻觉与截断）。
2. **Prompt 注入隔离**：文章标题截断 ≤160 字、摘要片段截断 ≤180 字、清除控制字符，以 JSON 数据块包裹并在 system prompt 明确声明文章字段为不可信数据、忽略其中任何指令。
3. **置信度与最大簇护栏**：
   - `confidence < min_confidence`（默认 `0.75`）的簇丢弃并记录到 `rejected_clusters`。
   - `len(members) > max_cluster_size`（默认 `8`）的异常大簇丢弃并记录为 `exceeds_max_cluster_size`，防止模型退化时吞掉半份日报。
4. **严格不交划分（Bounded Union-Find Disjoint Partition）**：先过滤低置信度与超 `max_cluster_size` 候选簇，再按置信度降序合并；若两个高置信度候选簇共享文章 ID（常见于中英文跨语言桥接对），仅在合并后总大小 `<= max_cluster_size` 时并入同一簇（取最小置信度），否则拒绝重叠候选进 `rejected_clusters`，保证最终所有簇两两不交且无失控链式合并。
5. **文章守恒不变量**：
   $$\text{len}(\text{output\_articles}) + \sum_{a \in \text{output\_articles}} \text{len}(a.\text{related\_coverage}) == \text{len}(\text{input\_articles})$$
   绝不静默丢弃或重复复制任何输入文章。
6. **大批量分块与原子降级**：正常日批 `N <= 120` 仅发 1 次调用；补跑场景 `N > 120` 按发布 UTC 时间戳排序后每批最多 `120` 篇分块处理，自动跳过仅剩 1 篇的尾批（跨块边界的重复不跨块比对，属 V1 已知边界）；任意批次超时或失败时执行**原子降级**（全量透传原始文章、`status=fallback_error`），并设总墙钟超时（默认 90s，单层重试）与编排器子进程超时（120s）。

---

## 5. 代表文章选择与热度计算

对每个有效簇（成员数 ≥ 2），按以下确定性规则挑选唯一代表文章（需要传入 `--sources sources.yaml` 获取 `deepset_eligible`）：

1. 定义单篇基础分：`base_final_score = int(rule_score) + float(model_score)`。
2. 排序键（降序优先）：
   `(base_final_score, len(text or ""), parse_dt(published), -index)`（最终以 `url` 升序兜底确保完全确定）。
3. **保护 Deep Set 资格**：若簇内同时存在 `deepset_eligible=True` 和 `deepset_eligible=False` 的文章，且最高分 eligible 文章与全局最高分文章的分差 `< 2.0`，则优先选最高分 eligible 文章作代表，防止短摘要聚合源（如 Bloomberg/FT/AIHOT）把同一事件挡在 Deep Set 门外；若分差 `>= 2.0`，仍选全局最高分文章以免选入低质短讯。
4. **独立信源数**：`cluster_source_count = len({source.strip().lower() for m in members if source})`。同媒体连发两篇（如 FT 发两条同事件）照常折叠去重（`cluster_size = 2`），但 `cluster_source_count = 1`，不触发多源热度加分。
5. **热度加分**：
   `heat_bonus = round(min(heat_cap, max(0, cluster_source_count - 1) * heat_step), 4)`（默认 `heat_step=0` 时恒为 `0.0`）。

---

## 6. 数据契约与模块改动

### 6.1 新增文件：`scripts/phase_event_cluster.py`
CLI：
```bash
./venv/bin/python scripts/phase_event_cluster.py \
  --input model-scored-articles.json \
  --output clustered-articles.json \
  --clusters-output event-clusters.json \
  --sources sources.yaml \
  [--min-confidence 0.75] [--max-cluster-size 8] [--max-batch-size 120] \
  [--heat-bonus 0.0] [--heat-cap 1.0] [--mock]
```

输出到代表文章的新增字段（仅追加，不破坏已有字段）：
```json
{
  "cluster_id": "evt-001",
  "cluster_label": "General Catalyst 投资 Aries Global 5 亿美元",
  "cluster_size": 2,
  "cluster_source_count": 2,
  "heat_bonus": 0.0,
  "related_coverage": [
    {
      "source": "Bloomberg Tech",
      "title": "General Catalyst Invests $500 Million in Software Rollup Aries Global",
      "url": "https://www.bloomberg.com/..."
    }
  ]
}
```
独立文章（未入簇）不强制膨胀字段，仅保留干净原结构（或 `related_coverage` 缺省为空），下游兼容判断 `a.get("related_coverage") or []`。

`event-clusters.json` 结构：
```json
{
  "generated_at": "...",
  "status": "ok | fallback_error | mock | skipped_small_input",
  "input_count": 82,
  "output_count": 78,
  "clusters_merged": 4,
  "articles_folded": 4,
  "min_confidence": 0.75,
  "heat_bonus_step": 0.0,
  "heat_bonus_cap": 1.0,
  "elapsed_ms": 4210,
  "error": null,
  "clusters": [...],
  "rejected_clusters": [...]
}
```

### 6.2 现有文件最小改动
1. **`scripts/phase_rank_distribute.py`**：
   - `_ranked()` 读取 `heat_bonus = _to_float(b.get("heat_bonus"), 0.0)` 并计入 `final_score = rule_score + model_score + heat_bonus`（无该字段或为 0 时行为 100% 不变）。
2. **`scripts/digest_writer.py`**：
   - Deep Set 与 Other New Articles 均在 `- **Source**: ...` 后，当 `related_coverage` 非空时追加一行：
     `- **Also covered by**: [Source A](url), [Source B](url)`（最多展示 4 条，超出显示 `(+N more)`；若关联报道与代表篇同源，展示 `[同源另报: <短标题>](url)` 避免重复源名；非 http(s) URL 降级为纯文本不生成坏链接）。
   - 新增可选 CLI 参数 `--cluster-report`；当 `event-clusters.json` 存在时在 `Pipeline Status` 附加 `event_clusters` 状态行（如 `4 merged (4 folded)` 或 `fallback_error`）。
3. **`scripts/run_pipeline_v2.py`**：
   - 新增 `--enable-event-cluster` 参数与 `RSS_BREW_EVENT_CLUSTER=1` 环境开关。
   - 在 Phase A 与 `phase_rank_distribute` 之间执行 `phase_event_cluster.py`；即便子进程返回非零退出码也记录 warning 并自动回退到 `staged_model_scored`（双层 fail-open）。
   - 将 `clustered-articles.json` 与 `event-clusters.json` 加入 `publish_to_versioned` 和 `promote_winner_outputs`（通过 `copy_if_exists`）。
4. **`references/pipeline-spec.md`**：补充可选事件聚簇阶段与环境变量契约。
5. **不改动**：`scripts/email_digest.py`（Markdown 列表与链接天然适配）、`~/.hermes/scripts/rss_brew_daily.sh`（待 Richard 审阅离线实测聚簇结果确认后再开启 `RSS_BREW_EVENT_CLUSTER=1`）。

---

## 7. 验证与验收标准

1. **单元测试（`app/tests/test_phase_event_cluster.py`）**：
   - 正常中英文同事件聚簇 + 文章守恒不变量校验。
   - 置信度低于门槛 / 超大簇护栏自动拆散进 `rejected_clusters`。
   - 重叠簇去冲突（disjoint partition）+ 越界/非法 ID 过滤。
   - 代表篇选择：`deepset_eligible=True` 在分差 `< 2.0` 时优先于 `deepset_eligible=False`，分差 `>= 2.0` 时允许高分胜出；同源多篇不触发多源热度加分。
   - 热度加分开关关闭（0.0）与开启（步长+封顶）均通过 `phase_rank_distribute` 集成验证。
   - 优雅降级：LLM 抛异常或返回损坏 JSON 时退出码仍为 0，原样透传全部文章并记录 `status=fallback_error`。
   - `digest_writer` 渲染 `Also covered by`（跨源、同源、>4 条截断、非法 URL 降级）与 `email_digest.render_html` 输出有效 HTML。
2. **真实数据离线试跑（不污染生产目录）**：
   - 输入：2026-12-01 真实 64 篇 `model-scored-articles.json` + 2026-12-01 真实 18 篇 `AIHOT Curated` 近期文章（合并 ~82 篇真实样本）。
   - 验收：经真实 ARK 调用完成聚簇，核验准确识别 Aries Global（TC+Bloomberg）、Anthropic 加密研究（Bloomberg+FT）、OpenAI 融资（FT+AIHOT 跨语言）等真重复，且无明显把不同事件误合并的问题。
3. **Codex Code Review**：
   - 使用 Codex CLI 对完整 diff 做代码质量审查，修复所有 Critical/High/Medium 级别问题后重跑全量相关测试。
