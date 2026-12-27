"""StateSchema — compile-time state structure definition for workflows."""

from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Optional, Tuple, Type

from operonx.core.states.ref import Ref, StreamPolicy

if TYPE_CHECKING:
    from operonx.core.states.state import MemoryState

__all__ = ["OP_META_VARS", "StateSchema"]

#: Variables every op has besides its declared outputs: its timing, its
#: cost and its error. A downstream ``op["error"]`` reads one of them.
OP_META_VARS = ("start_time", "end_time", "duration_ms", "cost_usd", "error")


class StateSchema:
    """Compile-time state structure for a workflow with O(1) resolution.

    Each (op, var) pair gets a unique storage slot. Refs define data flow:

    - ``pull_ref``: When reading a variable, pull value from source (1 hop).
    - ``push_ref``: When writing a variable, push value to target (1 hop).

    Internal data structures:

    - ``_var_to_idx``: Maps ``(op_name, var_name)`` to storage index.
    - ``_defaults``: Default values by index.
    - ``_pull_refs``: Pull source refs (``None`` if no pull).
    - ``_push_refs``: Push target refs (``None`` if no push).

    Example::

        schema = StateSchema(graph)
        state = schema.create_state(inputs={"x": 5})
        schema.show()  # Display all variable mappings
    """

    __slots__ = (
        "name",
        "_var_to_idx",
        "_defaults",
        "_pull_refs",
        "_push_refs",
        "_shared_indices",
        "_transient_indices",
        "_reducers",
        "_stream_policies",
        "_passed_roots",
    )

    def __init__(self, op: Any = None, name: Optional[str] = None):
        """Initialize the schema.

        Args:
            op: Optional graph op to load connections from.
            name: Optional workflow name (inferred from op if not provided).
        """
        self._var_to_idx: Dict[Tuple[str, str], int] = {}
        self._defaults: List[Any] = []
        self._pull_refs: List[Optional[Ref]] = []  # Pull data từ source khi đọc
        self._push_refs: List[Optional[Ref]] = []  # Push data đến target khi ghi
        self._shared_indices: set = set()  # indices of shared vars (graph-level, not per-context)
        # Indices whose per-context values are dropped once the consuming
        # context finishes, instead of being kept for the life of the run.
        # Seeded from ``@op(transient=True)`` outputs, then grown along pull
        # refs in ``_build`` — see TRANSIENT_PORTS_PLAN.md.
        self._transient_indices: set = set()
        self._reducers: Dict[
            int, Any
        ] = {}  # {shared_idx: reducer_fn}; applied at cell-write in _write_cell
        self._stream_policies: Dict[
            Tuple[str, str], StreamPolicy
        ] = {}  # Stream policies by (op, var)

        # {idx: root} for each subgraph output named like one of its inputs:
        # they share a cell. ``root`` is the declared cell the input was read
        # from, through any graphs between, or -1. See ``MemoryState.origin``.
        self._passed_roots: Dict[int, int] = {}

        self.name = name
        if op is not None:
            self.name = name or op.full_name
            self._load_from(op)
            self._register_ref_outputs()
            self._register_shared_vars(op)
            self._build()
            self._stamp_transient_vars(op)

    # =========================================================================
    # Xây dựng Schema
    # =========================================================================

    def _load_from(self, node) -> None:
        """Thu thập đệ quy tất cả biến từ cây node.

        inputs/outputs là Dict[str, Param] với:
        - Param.value: Ref hoặc literal value
        - Param.default: giá trị mặc định
        """
        op_name = node.full_name
        inputs = node.inputs or {}
        outputs = node.outputs or {}

        # Đăng ký các biến input
        for var_name, param in inputs.items():
            # Ưu tiên value (Ref hoặc literal), sau đó là default
            if param.value is not None:
                self._register(op_name, var_name, param.value)
            else:
                self._register(op_name, var_name, param.default)

        # Đăng ký các biến output
        for var_name, param in outputs.items():
            if isinstance(param.value, Ref):
                # Push ref: node.var -> target.var (push value to target khi ghi)
                ref = param.value
                if ref.has_transforms:
                    raise ValueError(
                        f"Push ref {op_name}.{var_name} -> {ref.source}.{ref.var} không được có operation"
                    )
                self._register_push_ref(op_name, var_name, Ref(ref.source, ref.var, is_output=True))
            elif (op_name, var_name) not in self._var_to_idx:
                # Không phải push ref, đăng ký với default
                self._register(op_name, var_name, param.default)

        # A transient op's declared outputs are the seeds. Metadata vars
        # (start_time, error, ...) are deliberately NOT marked: the tracer
        # reads them at EOF, and they are scalars rather than payloads.
        if getattr(node, "transient", False):
            for var_name in outputs:
                idx = self._var_to_idx.get((op_name, var_name), -1)
                if idx >= 0:
                    self._transient_indices.add(idx)

        # Đăng ký các biến metadata
        for meta_var in OP_META_VARS:
            self._register(op_name, meta_var, None)

        # Load đệ quy các op con
        # Iteration ops kế thừa từ GraphOp nên được handle bởi _ops recursion
        if hasattr(node, "_ops") and node._ops:
            for child in node._ops.values():
                self._load_from(child)

    def _register_shared_vars(self, root_op) -> None:
        """Register shared vars from PARENT.shared() / PARENT.declare() calls.

        Recurses into nested graphs. Also binds reducers to their shared
        indices when the graph declared ``PARENT.declare(reducers=...)``.
        """

        def _scan(node):
            shared = getattr(node, "_shared_vars", None)
            reducer_vars = getattr(node, "_reducer_vars", None) or {}
            if shared:
                for var_name, initial_value in shared.items():
                    self._register(node.full_name, var_name, initial_value)
                    key = (node.full_name, var_name)
                    if key in self._var_to_idx:
                        idx = self._var_to_idx[key]
                        self._shared_indices.add(idx)
                        if var_name in reducer_vars:
                            self._reducers[idx] = reducer_vars[var_name]
            if hasattr(node, "_ops") and node._ops:
                for child in node._ops.values():
                    if hasattr(child, "_shared_vars"):
                        _scan(child)

        _scan(root_op)

    def _register_ref_outputs(self) -> None:
        """Auto-register output vars for ops referenced by downstream Refs.

        When op A's input references op B's output via Ref(B, "x"),
        but B doesn't declare "x" as output (e.g. @op with yield that
        inspect.getsource can't parse), register (B.full_name, "x") in schema.

        This is a fallback — ops SHOULD declare outputs via return schema
        or explicit outputs dict. This catches the gap.
        """
        # Collect all Ref sources referenced in inputs
        refs_needed = []
        for (op_name, var_name), idx in list(self._var_to_idx.items()):
            value = self._defaults[idx]
            if isinstance(value, Ref) and not value.is_output:
                source_key = (value.source, value.var)
                if source_key not in self._var_to_idx:
                    refs_needed.append(source_key)

        for source_op, source_var in refs_needed:
            self._register(source_op, source_var, None)

    def _register(self, op: str, var: str, value: Any) -> None:
        """Đăng ký một biến (có thể gọi nhiều lần, Ref luôn được ưu tiên)."""
        key = (op, var)
        if key in self._var_to_idx:
            # Đã đăng ký - cập nhật nếu giá trị mới là Ref hoặc giá trị hiện tại là None
            idx = self._var_to_idx[key]
            current = self._defaults[idx]
            if isinstance(value, Ref) or (current is None and value is not None):
                self._defaults[idx] = value
            return

        # Biến mới - gán index
        idx = len(self._defaults)
        self._var_to_idx[key] = idx
        self._defaults.append(value)  # Có thể là Ref, được resolve trong _build()
        self._pull_refs.append(None)
        self._push_refs.append(None)

    def cells_of(self, op_names) -> Tuple[int, ...]:
        """The non-shared cell indices of the ops named (full names), of
        every op nested inside them, and of the cells their outputs push
        to: every cell an item those ops ran in can have written."""
        exact = set(op_names)
        prefixes = tuple(name + "." for name in exact)
        found = {
            idx
            for (op, _var), idx in self._var_to_idx.items()
            if op in exact or op.startswith(prefixes)
        }
        todo = list(found)
        while todo:
            ref = self._push_refs[todo.pop()]
            if ref is None:
                continue
            target = self._var_to_idx.get((ref.source, ref.var))
            if target is not None and target not in found:
                found.add(target)
                todo.append(target)
        return tuple(sorted(i for i in found if i not in self._shared_indices))

    def _register_push_ref(self, op: str, var: str, ref: Ref) -> None:
        """Đăng ký push ref (không overwrite pull ref)."""
        key = (op, var)
        if key not in self._var_to_idx:
            # Biến chưa tồn tại - đăng ký mới và set push ref
            idx = len(self._defaults)
            self._var_to_idx[key] = idx
            self._defaults.append(None)  # Không có default value
            self._pull_refs.append(None)  # Không có pull ref
            self._push_refs.append(ref)
            return
        # Biến đã tồn tại - lưu push ref riêng
        idx = self._var_to_idx[key]
        self._push_refs[idx] = ref

    def _build(self) -> None:
        """Resolve tất cả Ref sang index."""
        for key, idx in self._var_to_idx.items():
            # Resolve pull refs (Refs trong _defaults)
            value = self._defaults[idx]
            if isinstance(value, Ref):
                source_key = (value.source, value.var)
                source_idx = self._var_to_idx.get(source_key, -1)
                value.idx = source_idx  # Set source index trên Ref
                self._pull_refs[idx] = value
                self._defaults[idx] = None  # Xóa Ref, giá trị lấy từ source

                # Capture stream policy for scheduler O(1) lookup
                if value._stream_collect or value._stream_parallel:
                    self._stream_policies[key] = StreamPolicy(
                        collect=value._stream_collect,
                        parallel=value._stream_parallel,
                        parallel_max=value._stream_parallel_max or 0,
                    )

            # Resolve push refs
            push_ref = self._push_refs[idx]
            if push_ref is not None:
                target_key = (push_ref.source, push_ref.var)
                target_idx = self._var_to_idx.get(target_key, -1)
                push_ref.idx = target_idx

        written = {ref.idx for ref in self._push_refs if ref is not None and ref.idx >= 0}
        for idx in written - self._shared_indices:
            pull = self._pull_refs[idx]
            if pull is not None and not pull.is_output and pull.idx >= 0:
                self._passed_roots[idx] = self._read_from(idx)

        self._propagate_transient()

    def _read_from(self, idx: int) -> int:
        """The declared cell *idx* reads, unchanged, through the graphs between; else -1."""
        seen = set()
        while idx not in self._shared_indices:
            pull = self._pull_refs[idx]
            if pull is None or pull.idx < 0 or pull.has_transforms or idx in seen:
                return -1
            seen.add(idx)
            idx = pull.idx
        return idx

    def _stamp_transient_vars(self, root_op) -> None:
        """Tell each op which of its vars the tracer must not hold.

        A trace node keeps its inputs and outputs for the life of the run, so
        without this the tracer pins every payload the cells just released and
        eviction frees nothing. Runs after propagation, so a consumer that
        merely caches a transient pull is covered too.
        """
        if not self._transient_indices:
            return
        by_op: Dict[str, set] = {}
        for (op_name, var_name), idx in self._var_to_idx.items():
            if idx in self._transient_indices:
                by_op.setdefault(op_name, set()).add(var_name)

        def _walk(node):
            names = by_op.get(node.full_name)
            if names:
                node._transient_vars = names
            for child in (getattr(node, "_ops", None) or {}).values():
                _walk(child)

        _walk(root_op)

    def _propagate_transient(self) -> None:
        """Grow ``_transient_indices`` along pull refs, then validate.

        Reading an input caches it in the reader's own cell
        (``MemoryState.__getitem__``), so a payload is held by two cells per
        hop — measured as the *same object*, not a copy, which means evicting
        only the producer frees nothing. A cell that caches a pull from a
        transient source is therefore transient itself, and one
        ``@op(transient=True)`` on the producer stops the whole chain from
        retaining.

        Runs to a fixed point so chains of any length converge.
        """
        if not self._transient_indices:
            return

        changed = True
        while changed:
            changed = False
            for idx, pull in enumerate(self._pull_refs):
                if pull is None or idx in self._transient_indices:
                    continue
                if pull.idx in self._transient_indices:
                    self._transient_indices.add(idx)
                    changed = True

        # A shared cell outlives every context by definition, so it cannot be
        # transient. Marking one would silently drop graph-level state.
        overlap = self._transient_indices & self._shared_indices
        if overlap:
            names = [k for k, i in self._var_to_idx.items() if i in overlap]
            raise ValueError(
                "transient port feeds a shared/declared cell, which outlives "
                f"every context and cannot be evicted: {sorted(names)}. Write "
                "the value through a non-transient op if it must persist."
            )

        # v1 is 1-1: eviction fires when a context's last op finishes, which
        # is only safe if exactly one cell pulls the value. A second consumer
        # would need refcounting before release — not built, so reject it at
        # compile rather than silently hand the second reader a dropped cell.
        readers: Dict[int, list] = {}
        for idx, pull in enumerate(self._pull_refs):
            if pull is not None and pull.idx in self._transient_indices:
                readers.setdefault(pull.idx, []).append(idx)
        for src_idx, dsts in readers.items():
            if len(dsts) > 1:
                src = [k for k, i in self._var_to_idx.items() if i == src_idx]
                dst = [k for k, i in self._var_to_idx.items() if i in dsts]
                raise ValueError(
                    f"transient port {src} has {len(dsts)} consumers {sorted(dst)}; "
                    "v1 supports exactly one. Drop transient=True, or fan out "
                    "through a non-transient op."
                )

        # `.collect()` buffers until EOF, so a transient source would be
        # evicted out from under it. Fail at compile, naming the hop.
        for (op_name, var_name), policy in self._stream_policies.items():
            if not policy.collect:
                continue
            idx = self._var_to_idx.get((op_name, var_name), -1)
            pull = self._pull_refs[idx] if 0 <= idx < len(self._pull_refs) else None
            if pull is not None and pull.idx in self._transient_indices:
                raise ValueError(
                    f"{op_name}.{var_name} uses .collect() on a transient source "
                    f"({pull.source}.{pull.var}). collect() buffers every item "
                    "until EOF, which is exactly what transient exists to avoid."
                )

    # =========================================================================
    # Các Method Phân Giải Core (O(1))
    # =========================================================================

    def get_index(self, op: str, var: str) -> int:
        """Lấy storage index của một biến. Trả về -1 nếu không tìm thấy."""
        return self._var_to_idx.get((op, var), -1)

    def get_pull_ref(self, idx: int) -> Optional[Ref]:
        """Lấy pull Ref cho một index (None nếu không pull)."""
        if 0 <= idx < len(self._pull_refs):
            return self._pull_refs[idx]
        return None

    def get_push_ref(self, idx: int) -> Optional[Ref]:
        """Lấy push Ref cho một index (None nếu không push)."""
        if 0 <= idx < len(self._push_refs):
            return self._push_refs[idx]
        return None

    @property
    def num_indices(self) -> int:
        """Số lượng storage index."""
        return len(self._defaults)

    # =========================================================================
    # Các Method Xây Dựng Thủ Công
    # =========================================================================

    def set(self, op: str, var: str, value: Any) -> "StateSchema":
        """Set giá trị mặc định cho một biến."""
        key = (op, var)
        if key in self._var_to_idx:
            idx = self._var_to_idx[key]
            self._defaults[idx] = value
        else:
            self._register(op, var, value)
        return self

    # =========================================================================
    # Tạo State
    # =========================================================================

    def create_state(
        self, inputs: Dict[str, Any] = None, state_class: Type["MemoryState"] = None, **kwargs
    ) -> "MemoryState":
        """Tạo state mới từ schema này."""
        if state_class is None:
            from operonx.core.states.state import MemoryState

            state_class = MemoryState
        return state_class(schema=self, inputs=inputs, **kwargs)

    # =========================================================================
    # Collection Interface
    # =========================================================================

    def __iter__(self) -> Iterator[Tuple[str, str]]:
        """Duyệt qua tất cả cặp (op, var)."""
        return iter(self._var_to_idx.keys())

    def __getitem__(self, key: Tuple[str, str]) -> int:
        """Lấy index của (op, var). Raise KeyError nếu không tìm thấy."""
        if key in self._var_to_idx:
            return self._var_to_idx[key]
        raise KeyError(f"{key} không tìm thấy trong schema: {self.name}")

    def __contains__(self, key: Tuple[str, str]) -> bool:
        """Kiểm tra (op, var) đã được đăng ký chưa."""
        return key in self._var_to_idx

    def __len__(self) -> int:
        """Số lượng biến đã đăng ký."""
        return len(self._var_to_idx)

    def __repr__(self) -> str:
        pull = sum(1 for ref in self._pull_refs if ref is not None)
        push = sum(1 for ref in self._push_refs if ref is not None)
        return f"StateSchema(name='{self.name}', vars={len(self._var_to_idx)}, pull={pull}, push={push})"

    # =========================================================================
    # Debug
    # =========================================================================

    @staticmethod
    def _transforms_to_str(transforms: List[Tuple[str, Any]]) -> str:
        """Chuyển đổi danh sách transforms thành string dễ đọc như x['key'].upper()"""
        result = "x"
        for op, args in transforms:
            a = args[0] if args else None
            match op:
                case "getitem":
                    result += f"[{a!r}]"
                case "getattr":
                    result += f".{a}"
                case "call":
                    ca, kw = args
                    args_str = ", ".join(
                        [repr(x) for x in ca] + [f"{k}={v!r}" for k, v in kw.items()]
                    )
                    result += f"({args_str})"
                case "add":
                    result = f"({result} + {a!r})"
                case "radd":
                    result = f"({a!r} + {result})"
                case "sub":
                    result = f"({result} - {a!r})"
                case "rsub":
                    result = f"({a!r} - {result})"
                case "mul":
                    result = f"({result} * {a!r})"
                case "rmul":
                    result = f"({a!r} * {result})"
                case "truediv":
                    result = f"({result} / {a!r})"
                case "rtruediv":
                    result = f"({a!r} / {result})"
                case "floordiv":
                    result = f"({result} // {a!r})"
                case "rfloordiv":
                    result = f"({a!r} // {result})"
                case "mod":
                    result = f"({result} % {a!r})"
                case "rmod":
                    result = f"({a!r} % {result})"
                case "pow":
                    result = f"({result} ** {a!r})"
                case "rpow":
                    result = f"({a!r} ** {result})"
                case "neg":
                    result = f"(-{result})"
                case "apply":
                    func, _, _ = args
                    func_name = getattr(func, "__name__", repr(func))
                    result = f"{func_name}({result})"
                case _:
                    result += f".{op}(...)"
        return result

    def show(self) -> None:
        """Hiển thị debug cấu trúc schema."""
        print(f"\n=== StateSchema: {self.name} ===")

        # Xây dựng reverse index cho hiển thị
        idx_to_key = {idx: key for key, idx in self._var_to_idx.items()}

        for op, var in self:
            idx = self._var_to_idx[(op, var)]
            pull_ref = self._pull_refs[idx]
            push_ref = self._push_refs[idx]
            default = self._defaults[idx]

            parts = [f"{op}.{var} [{idx}]"]

            if pull_ref is not None:
                source_key = idx_to_key.get(pull_ref.idx, ("?", "?"))
                ops_str = (
                    f" {self._transforms_to_str(pull_ref._transforms)}"
                    if pull_ref.has_transforms
                    else ""
                )
                parts.append(f"<- pull {source_key[0]}.{source_key[1]}[{pull_ref.idx}]{ops_str}")

            if push_ref is not None:
                target_key = idx_to_key.get(push_ref.idx, ("?", "?"))
                parts.append(f"-> push {target_key[0]}.{target_key[1]}[{push_ref.idx}]")

            if pull_ref is None and push_ref is None:
                parts.append(f"= {default}")

            print(" ".join(parts))

        print(f"Tổng: {len(self._defaults)} biến")
