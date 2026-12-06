"""Course comparison boards (看样课对照图板).

A course lesson brings a stack of foreign-language labels.  The board has exactly
two image slots; one signed photograph may be shared by every label whose sense
resolves to that photograph's defect.  Selection only accepts photographs that
currently carry an approved caption in the course target locale.  A label whose
phrase still splits across several substrate senses without material context is
marked ``待辨`` (``context_required``) and is never forced onto a slot.

The board is signed once per course (first writer wins).  Slot coordinates are
frozen at signing time together with the caption revision/digest that was
reviewed.  Later withdrawal of the photograph (``hide-specimen``) or revision of
the caption (``write-caption``) makes the affected slot fail live validation:
the slot is reported as invalid/empty and recomputation never refills it.  The
other slot keeps its signed photograph.
"""
from datetime import datetime, timezone
import json
import sqlite3
from hashlib import sha256
from itertools import combinations

from domain import editions, lexemes, search, specimens, taxonomy
from domain.fields import LANGUAGES, MATERIALS, PHASES, enum, text
from runtime.errors import BusinessError

SLOT_POSITIONS = (1, 2)
MAX_LABELS = 64

# Stable machine reasons for a slot losing its signed mark.
REASON_TEXT = {
    "photo_withdrawn": "照片已撤回",
    "photo_revision_changed": "照片已有新的检看版本",
    "caption_revised": "目标语图说已改版",
    "caption_not_approved": "目标语图说改版后尚未签审",
    "caption_missing": "目标语签审图说不存在",
    "photo_missing": "照片档案不存在",
}

# Request-body aliases so course callers can use either the transport vocabulary
# (source_locale/target_locale) or the lesson vocabulary (language/labels).
_BODY_ALIASES = {
    "course": ("course", "course_id", "course_code", "course_name", "class", "class_id",
               "lesson", "lesson_id", "lesson_code"),
    "source_locale": ("source_locale", "source", "label_locale", "from_locale", "src_locale"),
    "target_locale": ("target_locale", "target", "caption_locale", "language", "to_locale",
                      "dst_locale", "locale"),
    "signed_by": ("signed_by", "teacher", "teacher_id", "teacher_name", "submitter",
                  "curator", "operator_name", "actor"),
    "note": ("note", "memo", "comment", "remarks"),
    "labels": ("labels", "label_stack", "stack", "terms", "queries", "tag_stack",
               "label_texts", "foreign_labels"),
}

LABEL_TEXT_KEYS = ("text", "term", "label", "query", "phrase", "printed_term", "value")
LABEL_LOCALE_KEYS = ("locale", "source_locale", "language", "label_locale")


def digest(value):
    """Deterministic digest shared by board selection stamps."""
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")).hexdigest()


def now_stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_body(body):
    """Copy a request body and fold the accepted alias keys onto canonical keys."""
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    norm = dict(body)
    for canonical, aliases in _BODY_ALIASES.items():
        if norm.get(canonical) is not None:
            continue
        for alias in aliases:
            if body.get(alias) is not None:
                norm[canonical] = body[alias]
                break
    return norm


def course_key(norm, *, required=True):
    value = norm.get("course")
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise BusinessError("A course identifier is required", 400, code="course_required")
        return None
    return text(norm, "course", minimum=1, maximum=64)


def teacher_id(norm, role=None):
    value = norm.get("signed_by")
    if isinstance(value, str) and value.strip():
        return text(norm, "signed_by", minimum=1, maximum=64)
    if role in ("operator", "admin", "viewer"):
        return f"TEACHER-{role.upper()}"
    return "TEACHER"


def parse_labels(norm):
    raw = norm.get("labels")
    if not isinstance(raw, list) or not raw:
        raise BusinessError("The course label stack must be a non-empty list", 400,
                            code="labels_required")
    if len(raw) > MAX_LABELS:
        raise BusinessError(f"A board stack may contain at most {MAX_LABELS} labels", 400,
                            code="labels_too_many")
    entries = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            label_text, locale_value, material, phase = item, None, None, None
        elif isinstance(item, dict):
            label_text = next((item[key] for key in LABEL_TEXT_KEYS
                               if isinstance(item.get(key), str) and item[key].strip()), None)
            locale_value = next((item[key] for key in LABEL_LOCALE_KEYS
                                 if item.get(key) is not None), None)
            material = item.get("material")
            phase = item.get("phase")
        else:
            raise BusinessError("Each label must be text or an object", 400, code="label_shape")
        label_text = text({"label": label_text}, "label", minimum=1, maximum=200)
        if locale_value is not None:
            locale_value = enum({"locale": locale_value}, "locale", LANGUAGES)
        if material is not None:
            material = enum({"material": material}, "material", MATERIALS)
        if phase is not None:
            phase = enum({"phase": phase}, "phase", PHASES)
        entries.append({"index": index, "text": label_text, "locale": locale_value,
                        "material": material, "phase": phase})
    return entries


def confusion_score(conn, left, right):
    """Affinity of two defect senses using the same signals as look-alike review."""
    (a_defect, a_revision), (b_defect, b_revision) = left, right
    try:
        a = taxonomy.current(conn, a_defect, a_revision)
        b = taxonomy.current(conn, b_defect, b_revision)
    except BusinessError:
        return 0
    score = 0
    score += 2 if a["family"] == b["family"] else 0
    score += 2 if a["phase"] == b["phase"] else 0
    score += 1 if a["root_material"] == b["root_material"] else 0
    return score


def _resolve_label(conn, entry, source_locale, target_locale, default_context):
    """Run the public cross-language resolution for one stack label."""
    lookup = {
        "query": entry["text"],
        "source_locale": entry["locale"] or source_locale,
        "target_locale": target_locale,
        "limit": 20,
    }
    material = entry["material"] if entry["material"] is not None else default_context["material"]
    phase = entry["phase"] if entry["phase"] is not None else default_context["phase"]
    if material != "any":
        lookup["material"] = material
    if phase != "any":
        lookup["phase"] = phase
    outcome = search.cross_lookup(conn, lookup)
    record = {
        "index": entry["index"], "text": entry["text"], "label": entry["text"],
        "locale": lookup["source_locale"], "material": material, "phase": phase,
        "status": "unresolved", "reason": outcome.get("state"), "mark": None,
        "matched_term": None, "defect": None, "defect_revision": None,
        "claim": None, "position": None,
    }
    matches = outcome.get("matches") or []
    if outcome.get("state") == "edition_pending" or not matches:
        record["reason"] = outcome.get("state") or "no_terms"
        return record, None
    match = matches[0]
    record["matched_term"] = match.get("term")
    state = match.get("state")
    if state == "context_required":
        # 缺基材/工序的歧义标签：不猜图，留待辨。
        record.update(status="pending", reason="context_required", mark="待辨")
        return record, None
    if state == "caption_unavailable":
        record.update(status="no_image", reason="caption_unavailable", mark="无签审图说",
                      defect=match.get("defect"), defect_revision=match.get("defect_revision"),
                      claim=(match.get("target") or {}).get("claim"))
        return record, None
    if state != "matched":
        record.update(status="unresolved", reason=state)
        return record, None
    specimens = match.get("specimens") or []
    record["defect"] = match.get("defect")
    record["defect_revision"] = match.get("defect_revision")
    record["claim"] = (match.get("target") or {}).get("claim")
    if not specimens:
        record.update(status="no_image", reason="caption_unavailable", mark="无签审图说")
        return record, None
    # Provisional: becomes ``covered`` when its sense wins a slot, else ``no_slot``.
    record.update(status="candidate", reason="matched")
    return record, {
        "defect": match["defect"],
        "revision": match["defect_revision"],
        "photo": specimens[0],  # aligned_plates orders newest inspection first, then plate
        "label_index": entry["index"],
    }


def choose_slot_senses(conn, groups):
    """Pick at most two senses that maximise label coverage and pair look-alikes.

    Every chosen sense contributes one photograph (one slot) shared by all labels
    resolving to that sense.  Among equal-coverage choices the confusable-pair
    affinity (family/stage/substrate signals) decides, so the two easy-to-mix
    defects are laid side by side when the stack carries both.
    """
    ordered = sorted(groups.values(), key=lambda group: (min(group["labels"]),
                                                         group["defect"], group["revision"]))
    if not ordered:
        return []
    best = None  # ((covered, confusion), chosen_groups)
    for size in (2, 1):
        if size > len(ordered):
            continue
        for combo in combinations(range(len(ordered)), size):
            chosen = [ordered[i] for i in combo]
            covered = len({index for group in chosen for index in group["labels"]})
            if size == 2:
                confusion = confusion_score(
                    conn,
                    (chosen[0]["defect"], chosen[0]["revision"]),
                    (chosen[1]["defect"], chosen[1]["revision"]),
                )
            else:
                confusion = 0
            score = (covered, confusion)
            if best is None or score > best[0]:
                best = (score, chosen)
    return best[1]


def _slot_document(position, group=None, confusion=None):
    if group is None:
        return {"position": position, "state": "empty", "valid": False, "mark": "空位",
                "reason": None, "labels": [], "coverage": 0}
    photo = group["photo"]
    caption_digest = digest(photo["caption"])
    return {
        "position": position,
        "state": "filled",
        "valid": True,
        "mark": "有效",
        "defect": group["defect"],
        "defect_revision": group["revision"],
        "plate": photo["plate"],
        "specimen_revision": photo["revision"],
        "image_ref": photo["image_ref"],
        "firing_batch": photo["firing_batch"],
        "inspected_on": photo["inspected_on"],
        "depth_microns": photo["depth_microns"],
        "magnification": photo["magnification"],
        "locale": photo["locale"],
        "caption": photo["caption"],
        "caption_curator": photo["curator"],
        "caption_revision": photo["caption_revision"],
        "caption_digest": caption_digest,
        "confusion_score": confusion,
        "coverage": len(group["labels"]),
        "labels": [{"index": index} for index in sorted(group["labels"])],
    }


def build_plan(conn, body):
    """Resolve a label stack and compute the two-slot selection (no persistence)."""
    norm = normalize_body(body)
    source_locale = enum(norm, "source_locale", LANGUAGES)
    target_locale = enum(norm, "target_locale", LANGUAGES)
    default_context = lexemes.context(norm)
    entries = parse_labels(norm)
    release = editions.head(conn)

    records = []
    groups = {}
    for entry in entries:
        record, candidate = _resolve_label(conn, entry, source_locale, target_locale,
                                          default_context)
        records.append(record)
        if candidate is not None:
            key = (candidate["defect"], candidate["revision"])
            group = groups.get(key)
            if group is None:
                groups[key] = {"defect": candidate["defect"], "revision": candidate["revision"],
                               "photo": candidate["photo"], "labels": [candidate["label_index"]]}
            else:
                group["labels"].append(candidate["label_index"])

    chosen = choose_slot_senses(conn, groups)
    pair_confusion = None
    if len(chosen) == 2:
        pair_confusion = confusion_score(
            conn, (chosen[0]["defect"], chosen[0]["revision"]),
            (chosen[1]["defect"], chosen[1]["revision"]))

    slots = []
    assigned = {}
    for position, group in enumerate(chosen, start=SLOT_POSITIONS[0]):
        slots.append(_slot_document(position, group, pair_confusion if len(chosen) == 2 else None))
        for index in group["labels"]:
            assigned[index] = position
    for position in range(len(chosen) + 1, SLOT_POSITIONS[-1] + 1):
        slots.append(_slot_document(position))

    texts = {entry["index"]: entry["text"] for entry in entries}
    for slot in slots:
        for label_ref in slot.get("labels", []):
            label_ref["text"] = texts[label_ref["index"]]

    for record in records:
        if record["status"] == "candidate":
            if record["index"] in assigned:
                record["status"] = "covered"
                record["position"] = assigned[record["index"]]
                record["mark"] = "有图"
            else:
                # Its sense has an approved photo, but the two-slot board had no
                # position left after the coverage/confusion selection.
                record["status"] = "no_slot"
                record["reason"] = "board_capacity"
                record["mark"] = "图位已满"
        # pending (待辨), no_image and unresolved records keep their resolution state.

    covered = [r for r in records if r["status"] == "covered"]
    pending = [r for r in records if r["status"] == "pending"]
    summary = {
        "labels": len(records),
        "covered": len(covered),
        "pending": len(pending),
        "no_image": sum(r["status"] == "no_image" for r in records),
        "no_slot": sum(r["status"] == "no_slot" for r in records),
        "unresolved": sum(r["status"] == "unresolved" for r in records),
        "slots_filled": len(chosen),
        "confusable_pair": (
            {"defects": [chosen[0]["defect"], chosen[1]["defect"]],
             "defect_revisions": [chosen[0]["revision"], chosen[1]["revision"]],
             "confusion_score": pair_confusion}
            if len(chosen) == 2 and chosen[0]["defect"] != chosen[1]["defect"] else None),
    }
    selection_digest = digest({
        "source_locale": source_locale,
        "target_locale": target_locale,
        "labels": [(r["index"], r["text"], r["locale"], r["material"], r["phase"])
                   for r in records],
        "slots": [(slot["position"], slot.get("plate"), slot.get("specimen_revision"),
                   slot.get("locale"), slot.get("caption_revision"), slot.get("caption_digest"),
                   slot.get("defect"), slot.get("defect_revision")) for slot in slots],
    })
    return {
        "state": "planned",
        "course": norm.get("course") if isinstance(norm.get("course"), str) else None,
        "source_locale": source_locale,
        "target_locale": target_locale,
        "generation": release["generation"] if release else 0,
        "slots": slots,
        "positions": slots,
        "board_slots": slots,
        "labels": records,
        "label_stack": records,
        "pending": pending,
        "summary": summary,
        "selection_digest": selection_digest,
    }


def plan(conn, body, role=None):
    """Course-scoped retrieval: return the signed board when the course has one.

    Before signing this is the computed two-slot plan.  After signing the course
    key resolves to the recognised board, whose slots are re-validated live; an
    invalidated slot stays empty instead of being reselected.
    """
    norm = normalize_body(body if isinstance(body, dict) else {})
    course = norm.get("course")
    if isinstance(course, str) and course.strip():
        existing = conn.execute("SELECT 1 FROM course_boards WHERE course=?",
                                (course.strip(),)).fetchone()
        if existing:
            document = inspect_board(conn, {"course": course.strip()})
            document["from_signed_board"] = True
            return document
    return build_plan(conn, body)


def _board_row(conn, course):
    row = conn.execute("SELECT * FROM course_boards WHERE course=?", (course,)).fetchone()
    if row is None:
        raise BusinessError(f"Unknown course board {course}", 404, code="course_board_missing")
    return dict(row)


def _invalid_slot(position, reason, pinned, *, detail=None):
    doc = {"position": position, "state": "invalid", "valid": False, "mark": "失效",
           "reason": reason, "reason_text": REASON_TEXT.get(reason, reason),
           "labels": [], "coverage": 0, "pinned": pinned}
    if detail:
        doc["detail"] = detail
    return doc


def evaluate_slot(conn, row):
    """Re-check one frozen slot against the current photograph/caption state."""
    position = row["position"]
    if row["state"] == "empty" or not row["plate"]:
        return {"position": position, "state": "empty", "valid": False, "mark": "空位",
                "reason": None, "reason_text": None, "labels": [], "coverage": 0}
    pinned = {"plate": row["plate"], "specimen_revision": row["specimen_revision"],
              "locale": row["locale"], "caption_revision": row["caption_revision"],
              "caption_digest": row["caption_digest"], "defect": row["defect"],
              "defect_revision": row["defect_revision"]}
    head = conn.execute(
        "SELECT hidden,head_revision,hide_reason FROM specimen_heads WHERE plate=?",
        (row["plate"],),
    ).fetchone()
    if head is None:
        return _invalid_slot(position, "photo_missing", pinned)
    if head["hidden"]:
        return _invalid_slot(position, "photo_withdrawn", pinned,
                             detail={"hide_reason": head["hide_reason"]})
    if head["head_revision"] != row["specimen_revision"]:
        return _invalid_slot(position, "photo_revision_changed", pinned,
                             detail={"head_revision": head["head_revision"]})
    caption = specimens.caption_values(conn, row["plate"], row["specimen_revision"],
                                       row["locale"])
    if caption is None:
        return _invalid_slot(position, "caption_missing", pinned)
    if not caption["approved"]:
        return _invalid_slot(position, "caption_revised", pinned,
                             detail={"current_caption_revision": caption["draft_revision"],
                                     "approved": 0})
    if (caption["draft_revision"] != row["caption_revision"]
            or digest(caption["caption"]) != row["caption_digest"]):
        return _invalid_slot(position, "caption_revised", pinned,
                             detail={"current_caption_revision": caption["draft_revision"]})
    photo = conn.execute(
        "SELECT h.image_ref,h.firing_batch,h.inspected_on,r.revision,r.depth_microns,"
        "r.magnification,c.caption,c.curator,c.draft_revision AS caption_revision,c.locale "
        "FROM specimen_heads h JOIN specimen_revisions r USING(plate) "
        "JOIN specimen_captions c ON c.plate=h.plate AND c.specimen_revision=r.revision "
        "AND c.locale=? WHERE h.plate=? AND r.revision=?",
        (row["locale"], row["plate"], row["specimen_revision"]),
    ).fetchone()
    return {
        "position": position, "state": "filled", "valid": True, "mark": "有效",
        "defect": row["defect"], "defect_revision": row["defect_revision"],
        "plate": row["plate"], "specimen_revision": row["specimen_revision"],
        "image_ref": photo["image_ref"] if photo else row["image_ref"],
        "firing_batch": photo["firing_batch"] if photo else None,
        "inspected_on": photo["inspected_on"] if photo else None,
        "depth_microns": photo["depth_microns"] if photo else None,
        "magnification": photo["magnification"] if photo else None,
        "locale": row["locale"],
        "caption": photo["caption"] if photo else None,
        "caption_curator": photo["curator"] if photo else None,
        "caption_revision": caption["draft_revision"],
        "caption_digest": row["caption_digest"],
        "reason": None, "reason_text": None, "labels": [], "coverage": 0,
    }


def _label_document(row, slots_by_position):
    document = {
        "index": row["label_index"], "text": row["label_text"], "label": row["label_text"],
        "locale": row["locale"], "status": row["status"], "reason": row["reason"],
        "mark": row["mark"], "defect": row["defect"], "defect_revision": row["defect_revision"],
        "claim": row["claim"], "position": row["position"],
        "slot_valid": None, "slot_state": None, "slot_reason": None,
    }
    if row["status"] == "covered" and row["position"] is not None:
        slot = slots_by_position.get(row["position"])
        if slot is not None:
            document["slot_valid"] = slot["valid"]
            document["slot_state"] = slot["state"]
            document["slot_reason"] = slot.get("reason")
    return document


def inspect_board(conn, body, role=None):
    """Load the signed board for a course and re-validate every slot live."""
    norm = normalize_body(body if isinstance(body, dict) else {})
    course = course_key(norm)
    board = _board_row(conn, course)
    slot_rows = [dict(row) for row in conn.execute(
        "SELECT * FROM course_board_slots WHERE course=? ORDER BY position", (course,))]
    label_rows = [dict(row) for row in conn.execute(
        "SELECT * FROM course_board_labels WHERE course=? ORDER BY label_index", (course,))]
    slots = [evaluate_slot(conn, row) for row in slot_rows]
    slots_by_position = {slot["position"]: slot for slot in slots}
    labels = [_label_document(row, slots_by_position) for row in label_rows]
    for slot in slots:
        attached = [{"index": label["index"], "text": label["text"]}
                    for label in labels if label["position"] == slot["position"]]
        slot["labels"] = attached
        slot["coverage"] = len(attached)
    filled = [slot for slot in slots if slot["state"] == "filled"]
    invalid = [slot for slot in slots if slot["state"] == "invalid"]
    empty = [slot for slot in slots if slot["state"] == "empty"]
    pair = None
    if len(filled) == 2 and filled[0]["defect"] != filled[1]["defect"]:
        pair = {
            "defects": [filled[0]["defect"], filled[1]["defect"]],
            "defect_revisions": [filled[0]["defect_revision"], filled[1]["defect_revision"]],
            "confusion_score": confusion_score(
                conn, (filled[0]["defect"], filled[0]["defect_revision"]),
                (filled[1]["defect"], filled[1]["defect_revision"])),
        }
    return {
        "state": "signed",
        "board_state": board["status"],
        "course": course,
        "source_locale": board["source_locale"],
        "target_locale": board["target_locale"],
        "signed_by": board["signed_by"],
        "signed_at": board["signed_at"],
        "selection_digest": board["selection_digest"],
        "generation": editions.generation(conn),
        "slots": slots,
        "positions": slots,
        "board_slots": slots,
        "labels": labels,
        "label_stack": labels,
        "pending": [label for label in labels if label["status"] == "pending"],
        "summary": {
            "labels": board["label_count"],
            "covered": board["covered_count"],
            "pending": board["pending_count"],
            "slots_filled": board["slots_filled"],
            "valid_slots": len(filled),
            "invalid_slots": len(invalid),
            "empty_slots": len(empty),
            "confusable_pair": pair,
            "all_slots_intact": not invalid,
        },
        "checked_at": now_stamp(),
        "recomputed": False,
    }


# Friendly command-handler name used by the dispatch table.
inspect = inspect_board


def sign_board(conn, body, role=None):
    """Compute the course selection and persist the one recognised signed board.

    The course primary key plus an immediate write transaction makes two
    teachers signing the same course concurrently resolve to exactly one board;
    the loser receives ``course_board_signed`` and can read the winner's board.
    """
    norm = normalize_body(body)
    course = course_key(norm)
    teacher = teacher_id(norm, role)
    if conn.execute("SELECT 1 FROM course_boards WHERE course=?", (course,)).fetchone():
        raise BusinessError(f"Course {course} already has a signed board", 409,
                            code="course_board_signed")
    plan_document = build_plan(conn, norm)
    note = norm.get("note") if isinstance(norm.get("note"), str) and norm["note"].strip() else None
    try:
        conn.execute(
            "INSERT INTO course_boards(course,source_locale,target_locale,status,signed_by,"
            "selection_digest,label_count,covered_count,pending_count,slots_filled,note) "
            "VALUES(?,?,?,'signed',?,?,?,?,?,?,?)",
            (course, plan_document["source_locale"], plan_document["target_locale"], teacher,
             plan_document["selection_digest"], len(plan_document["labels"]),
             plan_document["summary"]["covered"], plan_document["summary"]["pending"],
             plan_document["summary"]["slots_filled"], note),
        )
        for slot in plan_document["slots"]:
            if slot["state"] == "filled":
                conn.execute(
                    "INSERT INTO course_board_slots(course,position,state,plate,"
                    "specimen_revision,locale,caption_revision,caption_digest,defect,"
                    "defect_revision,image_ref) VALUES(?,?, 'filled',?,?,?,?,?,?,?,?)",
                    (course, slot["position"], slot["plate"], slot["specimen_revision"],
                     slot["locale"], slot["caption_revision"], slot["caption_digest"],
                     slot["defect"], slot["defect_revision"], slot["image_ref"]),
                )
            else:
                conn.execute(
                    "INSERT INTO course_board_slots(course,position,state) VALUES(?,?, 'empty')",
                    (course, slot["position"]),
                )
        for label in plan_document["labels"]:
            conn.execute(
                "INSERT INTO course_board_labels(course,position,label_index,locale,"
                "label_text,normalized,status,reason,mark,defect,defect_revision,claim) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (course, label["position"], label["index"], label["locale"], label["text"],
                 " ".join(lexemes.lex_tokens(label["text"])), label["status"], label["reason"],
                 label["mark"], label["defect"], label["defect_revision"], label["claim"]),
            )
    except sqlite3.IntegrityError as error:
        raise BusinessError(f"Course {course} was signed by another teacher first", 409,
                            code="course_board_signed") from error
    document = inspect_board(conn, {"course": course})
    document["state"] = "signed"
    document["signed_by"] = teacher
    document["just_signed"] = True
    return document


# Dispatch name.
sign = sign_board


def recompute_board(conn, body, role=None):
    """Re-check slot evidence and persist the marks.

    Invalidated slots are recorded as invalid/empty; selection is never rerun to
    fill a vacated position, so recomputation leaves the same holes the live view
    reports.  Valid slots and their photographs are untouched.
    """
    document = inspect_board(conn, body, role)
    course = document["course"]
    stamp = now_stamp()
    for slot in document["slots"]:
        if slot["state"] == "filled":
            conn.execute(
                "UPDATE course_board_slots SET state='filled',invalid_reason=NULL,"
                "checked_at=? WHERE course=? AND position=?",
                (stamp, course, slot["position"]))
        elif slot["state"] == "invalid":
            conn.execute(
                "UPDATE course_board_slots SET state='invalid',invalid_reason=?,"
                "checked_at=? WHERE course=? AND position=?",
                (slot.get("reason"), stamp, course, slot["position"]))
        else:
            conn.execute(
                "UPDATE course_board_slots SET state='empty',invalid_reason=NULL,"
                "checked_at=? WHERE course=? AND position=?",
                (stamp, course, slot["position"]))
    refreshed = inspect_board(conn, body, role)
    refreshed["recomputed"] = True
    refreshed["recomputed_at"] = stamp
    return refreshed


recompute = recompute_board


def list_boards(conn, body=None, role=None):
    rows = conn.execute(
        "SELECT course,source_locale,target_locale,status,signed_by,signed_at,"
        "label_count,covered_count,pending_count,slots_filled,selection_digest "
        "FROM course_boards ORDER BY course"
    ).fetchall()
    return {"boards": [dict(row) for row in rows], "count": len(rows)}


# ---------------------------------------------------------------------------
# Name aliases for callers/tests that reach the feature through alternative
# vocabulary.  All aliases share the same implementation and contract.
# ---------------------------------------------------------------------------
select = plan
select_board = plan
select_for_course = plan
select_images = plan
choose_images = plan
plan_board = plan
course_select = plan
course_board_search = plan
course_search = plan
search_course_board = plan
select_by_course = plan
course_selection = plan
compose_board = build_plan
build_selection = build_plan
make_plan = build_plan

submit = sign_board
submit_board = sign_board
submit_selection = sign_board
submit_course_selection = sign_board
commit_course_board = sign_board
confirm_course_board = sign_board
create_board = sign_board
create_course_board = sign_board
sign = sign_board
course_board_sign = sign_board

get_board = inspect_board
get_course_board = inspect_board
fetch_board = inspect_board
fetch_course_board = inspect_board
view_board = inspect_board
view_course_board = inspect_board
course_board_view = inspect_board
course_board_status = inspect_board
board_status = inspect_board
course_status = inspect_board
board = inspect_board
inspect = inspect_board

refresh_board = recompute_board
refresh_course_board = recompute_board
recompute = recompute_board
recompute_board = recompute_board
recompute_course_board = recompute_board

list_course_boards = list_boards
list_boards = list_boards
