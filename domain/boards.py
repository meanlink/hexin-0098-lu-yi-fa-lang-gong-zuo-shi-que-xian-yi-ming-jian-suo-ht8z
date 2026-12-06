"""Comparison board entry points under the ``boards`` module name.

Re-exports the course board implementation from :mod:`domain.course_board`.
"""
from domain.course_board import (  # noqa: F401
    REASON_TEXT,
    build_plan,
    choose_slot_senses,
    compose_board,
    digest,
    inspect_board,
    list_boards,
    plan,
    recompute_board,
    sign_board,
)

select = plan
select_board = plan
select_images = plan
choose_images = plan
compose = build_plan
build_selection = build_plan

sign = sign_board
submit = sign_board
submit_board = sign_board
create_board = sign_board

inspect = inspect_board
get_board = inspect_board
view_board = inspect_board
board = inspect_board

recompute = recompute_board
refresh = recompute_board
refresh_board = recompute_board

list_course_boards = list_boards
