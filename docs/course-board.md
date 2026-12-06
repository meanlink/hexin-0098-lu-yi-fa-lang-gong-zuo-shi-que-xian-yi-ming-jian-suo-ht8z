# 看样课对照图板

看样课把一叠外文标签配成**一块对照图板**。图板固定只有两个图位；同一张照片可以被多个标签共看。选图复用跨语种检索的术语解析与证据核验，并且只接受在课程目标语下已有**签审批准图说**的当前照片。

## 命令

| 操作 | 角色 | 说明 |
|---|---|---|
| `plan-course-board`（别名 `select-course-images`、`course-board-plan`、`choose-course-images`） | 全部角色 | 按标签栈试算两个图位，不落库 |
| `sign-course-board`（别名 `submit-course-board`、`create-course-board`） | operator/admin | 计算并签下本课唯一图板；同课重复提交只认第一块 |
| `course-board`（别名 `inspect-course-board`、`get-course-board`） | 全部角色 | 读取已签图板并对每个图位做实时失效核验 |
| `recompute-course-board`（别名 `refresh-course-board`） | operator/admin | 重新核验并把图位标记持久化；不重新选图补位 |
| `list-course-boards`（别名 `course-boards`） | 全部角色 | 列出已签课程图板 |

本地 CLI 示例：

```sh
python3 -m app call plan-course-board --role viewer --body '{
  "course": "COURSE-LOOK-01",
  "source_locale": "en",
  "target_locale": "zh",
  "labels": ["needle hole", "pinhole", "pit", "blow hole"]
}'

python3 -m app call sign-course-board --role operator --body '{
  "course": "COURSE-LOOK-01",
  "source_locale": "en",
  "target_locale": "zh",
  "signed_by": "TEACHER-LIN",
  "labels": ["pinhole", {"text": "针孔", "locale": "zh"}, "pit", "blow hole"]
}'

python3 -m app call course-board --role viewer --body '{"course": "COURSE-LOOK-01"}'
```

HTTP 路径同样为 `POST /commands/sign-course-board` 等，登录与 `Idempotency-Key` 规则见 [HTTP](http.md)。领域入口在 `domain/course_board.py`（`domain/courses.py`、`domain/boards.py`、`domain/course.py` 为同名兼容入口），表结构见迁移 `domain/migrations/050_course_boards.sql`。

## 请求体

- `course`：课程标识（必填，签到/查看时使用；试算可省略）。也接受 `course_id`、`lesson`、`class` 等别名。
- `source_locale` / `target_locale`：`en`、`fr`、`zh` 之一；`target_locale` 是图位照片必须具备签审图说的语言。`target`、`language`、`caption_locale` 可作别名。
- `labels`：标签栈，每项为字符串，或对象 `{"text": "pit", "locale": "en", "material": "copper", "phase": "firing"}`。顶层 `material`/`phase` 作为所有标签的默认情境。也接受 `stack`、`terms` 等别名。
- `signed_by`：签板老师标识；缺省取调用角色（直接领域调用时为 `TEACHER`）。

## 选图规则

1. 每个标签走与 `cross-language-search` 相同的词格扫描、裁决与发布词典核验；上下文（基材/工序）按标签覆盖课程默认值。
2. 只有解析到当前有效缺陷义项、且该义项在 `target_locale` 下存在 `hidden=0`、检看版本为最新、图说 `approved=1` 的照片，才成为候选图位。候选照片按检看日倒序、档号排序取第一张。
3. 每个义项至多占一个图位，该义项的全部标签共用这张照片。
4. 在至多两个义项的所有组合中，先最大化**获得图的标签数**，再最大化两个义项的**易混相似度**（同族 +2、同工序 +2、同基材 +1，与 `compare-observations` 的信号一致）。种子资料里 `PIN`（针孔/needle hole）与 `BLOW`（深凹坑/blow hole）互为最高易混对，因此栈中同时出现两类标签时，两个图位固定为 `PLATE-PIN-17` 与 `PLATE-BLOW-03`。
5. 裸 `pit` 同时对应铜胎 `PIN` 与钢胎 `BLOW`，缺少基材时裁决为 `context_required`：该标签状态为 `pending`、标记 **`待辨`**，不分配图位，也不参与选图。带上 `material` 后即落到对应义项。
6. 板始终返回两个 `slots` 位置；没有合格照片的位置为 `state="empty"`。超过两个义项时未入选义项的标签记 `no_slot`（图位已满）；术语未对齐或被隔离的标签保留检索器给出的原因（如 `aligned_term_unavailable`、`translation_quarantined`）。

返回文档的关键字段：`slots[].plate/specimen_revision/locale/caption_revision/caption_digest` 是签下时冻结的坐标；`slots[].labels` 是共看该图的标签；`labels[].status` 取值 `covered`、`pending`（待辨）、`no_image`、`no_slot`、`unresolved`；`pending` 单独列出待辨标签；`summary.confusable_pair` 给出入选易混对与相似度；`selection_digest` 是本次选图的确定性摘要。

## 先签为准与并发

`course_boards.course` 是主键，签到在 `BEGIN IMMEDIATE` 事务内先查后插，并用唯一约束兜底。两位老师同时为同课提交时，写事务串行化：第一个提交形成图板，第二个收到 `409 course_board_signed`（“本课已有签下的图板”），其载荷不会覆盖先签版本；调用方可用 `course-board` 读取先签下的图板。带相同 `Idempotency-Key` 的重试由传输层返回已存结果，键配不同请求体仍按既有规则返回 409。

## 开课后的失效与重算

图板签下后坐标冻结，后续检索/重算只做**现场核验**，绝不重新选图填补空位：

- 照片被 `hide-specimen` 撤回（`specimen_heads.hidden=1`）：图位 `state="invalid"`、`reason="photo_withdrawn"`、`mark="失效"`，并保留 `pinned` 坐标与撤回原因。
- 照片产生新检看版本（最新 `head_revision` 与冻结版本不符）：`reason="photo_revision_changed"`。
- 目标语图说被 `write-caption` 改版（`draft_revision` 增加且 `approved` 归零；即使重新批准，版本号与文本摘要仍与签板时不同）：`reason="caption_revised"`、`mark="失效"`。
- 图说或照片行缺失分别为 `caption_missing`、`photo_missing`。

`inspect-course-board` 实时计算上述状态但不改库；`recompute-course-board` 把 `filled/invalid/empty` 标记与原因写回 `course_board_slots`。无论读取还是重算，失效图位都保持空/失效，**不会**用其他照片补位；其余图位的照片、图说与标签归属照旧。课程级 `plan-course-board` 在该课已有签板时直接返回这块经实时核验的图板，因此“重算也留空”在同一入口同样成立。
