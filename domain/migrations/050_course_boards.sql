-- 看样课对照图板：每课一块已签板，板上固定两个图位。
-- 选图在签下时冻结照片与目标语签审图说的版本坐标；开课后的撤回/改版只让
-- 对应图位的现场校验失效，不会重算补位，其余图位保持原样。

CREATE TABLE course_boards(
    course TEXT PRIMARY KEY,
    source_locale TEXT NOT NULL CHECK(source_locale IN ('en','fr','zh')),
    target_locale TEXT NOT NULL CHECK(target_locale IN ('en','fr','zh')),
    status TEXT NOT NULL DEFAULT 'signed' CHECK(status IN ('signed')),
    signed_by TEXT NOT NULL,
    signed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    selection_digest TEXT NOT NULL,
    label_count INTEGER NOT NULL CHECK(label_count>=1),
    covered_count INTEGER NOT NULL CHECK(covered_count>=0),
    pending_count INTEGER NOT NULL CHECK(pending_count>=0),
    slots_filled INTEGER NOT NULL CHECK(slots_filled BETWEEN 0 AND 2),
    note TEXT
) WITHOUT ROWID;

CREATE TABLE course_board_slots(
    course TEXT NOT NULL REFERENCES course_boards(course),
    position INTEGER NOT NULL CHECK(position IN (1,2)),
    state TEXT NOT NULL DEFAULT 'filled' CHECK(state IN ('filled','empty','invalid')),
    plate TEXT,
    specimen_revision INTEGER,
    locale TEXT CHECK(locale IN ('en','fr','zh')),
    caption_revision INTEGER CHECK(caption_revision>0),
    caption_digest TEXT,
    defect TEXT,
    defect_revision INTEGER,
    image_ref TEXT,
    invalid_reason TEXT,
    checked_at TEXT,
    PRIMARY KEY(course,position),
    FOREIGN KEY(course) REFERENCES course_boards(course),
    FOREIGN KEY(plate,specimen_revision) REFERENCES specimen_revisions(plate,revision)
) WITHOUT ROWID;

CREATE INDEX course_board_slot_defect ON course_board_slots(defect,defect_revision);

CREATE TABLE course_board_labels(
    course TEXT NOT NULL REFERENCES course_boards(course),
    position INTEGER CHECK(position IN (1,2)),
    label_index INTEGER NOT NULL CHECK(label_index>=0),
    locale TEXT NOT NULL CHECK(locale IN ('en','fr','zh')),
    label_text TEXT NOT NULL,
    normalized TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('covered','pending','no_image','no_slot','unresolved')),
    reason TEXT,
    mark TEXT,
    defect TEXT,
    defect_revision INTEGER,
    claim TEXT,
    PRIMARY KEY(course,label_index),
    FOREIGN KEY(course) REFERENCES course_boards(course),
    FOREIGN KEY(defect,defect_revision) REFERENCES defect_revisions(defect,revision)
) WITHOUT ROWID;

CREATE INDEX course_board_label_position ON course_board_labels(course,position);
