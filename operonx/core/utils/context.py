"""Quản lý context cho graph hiện tại."""

import contextvars

# Context variable lưu trữ graph đang thực thi
_current_graph = contextvars.ContextVar("current_graph")

#: The `@operon` being built (`operonx.app.tree`), or None. The engine only
#: asks whether one is: a block made outside any graph, and `>>` with no graph
#: to receive it, are refused there (V2_SYSTEM_PLAN.md §2.2).
_current_operon = contextvars.ContextVar("current_operon", default=None)


def get_current():
    """Lấy graph hiện tại từ context.

    Returns:
        Graph hiện tại hoặc None nếu không có graph nào đang thực thi.
    """
    try:
        return _current_graph.get()
    except LookupError:
        return None
