"""Các kiểu config edge cho operonx."""

from typing import Literal

from pydantic import BaseModel

EdgeType = Literal["normal", "lookback", "condition", "error"]


class EdgeConfig(BaseModel):
    """Config cho các edge giữa các node trong workflow graph.

    Attributes:
        from_node: Tên node nguồn
        to_node: Tên node đích
        type: Loại edge (normal, lookback, condition, error). ``error`` is
              ``op.on_error(handler)``: taken only when the op fails.
        soft: Nếu True, edge này không được tính vào ready_count.
              Dùng cho các đầu ra nhánh khi chỉ một nhánh được thực thi.
              Được tạo bằng toán tử > thay vì >>
        auto_soft: Debug flag — True nếu edge được auto-softened bởi
                   _auto_soften_edges (không phải user viết ``~`` hay ``>``).
                   Không được serialize sang Rust.
        pinned_hard: True nếu user gọi ``add_edge(..., hard=True)`` để opt out
                     của auto-softening. Không serialize sang Rust.
        also_error: A normal edge that is also the source's error edge
                    (``a >> h`` and ``a.on_error(h)``): ``h`` runs once when
                    ``a`` ends, either way; the two count as one arrival.
    """

    from_node: str
    to_node: str
    type: EdgeType = "normal"
    soft: bool = False
    auto_soft: bool = False
    pinned_hard: bool = False
    also_error: bool = False
