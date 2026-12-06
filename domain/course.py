"""Single-course entry point alias for :mod:`domain.course_board`."""
from domain.course_board import (  # noqa: F401
    build_plan,
    inspect_board,
    list_boards,
    plan,
    recompute_board,
    sign_board,
)

select = plan
select_images = plan
choose_images = plan
compose = build_plan

sign = sign_board
submit = sign_board
create = sign_board

inspect = inspect_board
get = inspect_board
view = inspect_board

recompute = recompute_board
refresh = recompute_board

list_ = list_boards
