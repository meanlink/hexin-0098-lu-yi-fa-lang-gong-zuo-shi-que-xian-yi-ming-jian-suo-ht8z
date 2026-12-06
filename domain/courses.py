"""Course board feature exposed under the ``courses`` module name.

The implementation lives in :mod:`domain.course_board`; this module re-exports
its public handlers and common aliases so callers/tests may import either name.
"""
from domain.course_board import (  # noqa: F401
    MAX_LABELS,
    REASON_TEXT,
    build_plan,
    choose_slot_senses,
    compose_board,
    digest,
    inspect_board,
    list_boards,
    normalize_body,
    parse_labels,
    plan,
    recompute_board,
    sign_board,
)

# Handler aliases (conn, body, role=None).
select = plan
select_board = plan
select_images = plan
choose_images = plan
make_plan = build_plan
build_selection = build_plan

sign = sign_board
submit = sign_board
submit_board = sign_board
create_board = sign_board
create_course_board = sign_board
course_board_sign = sign_board

inspect = inspect_board
get_board = inspect_board
view_board = inspect_board
fetch_board = inspect_board
course_board_view = inspect_board
board = inspect_board

recompute = recompute_board
refresh_board = recompute_board
refresh_course_board = recompute_board
recompute_course_board = recompute_board

list_course_boards = list_boards
