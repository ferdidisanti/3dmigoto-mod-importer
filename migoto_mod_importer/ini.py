# SPDX-License-Identifier: GPL-3.0-or-later
"""Parser and mini interpreter for 3DMigoto mod .ini files.

3DMigoto inis are not plain key=value files: section bodies are small programs
(if/elif/else, variables, `run =` calls, resource aliases) executed whenever the
game binds a buffer with a matching hash.  We run them offline and record which
buffers get bound and which index ranges get drawn.
"""
import itertools
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

MAX_COMBOS = 64
MAX_CALL_DEPTH = 24
MAX_INI_BYTES = 32 * 1024 * 1024


@dataclass
class Section:
    name: str        # original spelling, for display
    ns: str          # namespace, lower case
    body: list = field(default_factory=list)  # nested statements

    def get(self, key):
        """Last plain `key = value` at the top level of the section."""
        return next((s[2] for s in reversed(self.body) if s[0] == "set" and s[1] == key), None)


# Statements: ("set", key_lower, value, preceding_comment)
#             ("if", [(condition or None, [statements]), ...])

def parse_body(lines):
    root = []
    stack = [root]
    chains = []
    comment = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            text = line.lstrip("; ").strip()
            # EFMI Tools explains itself between the name and the draw command
            if text.lower().startswith("draw object") or not comment.lower().startswith("draw object"):
                comment = text
            continue
        low = line.lower()
        if re.match(r"if\b", low):
            chain = [(line[2:].strip(), [])]
            stack[-1].append(("if", chain))
            chains.append(chain)
            stack.append(chain[0][1])
        elif re.match(r"(elif|else\s+if)\b", low) and chains:
            stack.pop()
            chains[-1].append((re.sub(r"(?i)^(elif|else\s+if)", "", line).strip(), []))
            stack.append(chains[-1][-1][1])
        elif low == "else" and chains:
            stack.pop()
            chains[-1].append((None, []))
            stack.append(chains[-1][-1][1])
        elif low == "endif":
            if chains:
                stack.pop()
                chains.pop()
        elif "=" in line:
            key, value = line.split("=", 1)
            key = re.sub(r"\s+", " ", key.strip().lower())
            stack[-1].append(("set", key, value.strip(), comment))
            comment = ""
    return root


class IniFile:
    """A mod .ini plus any sibling inis whose sections it may reference."""

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.root = self.path.parent
        self.sections = []           # sections of the chosen ini, in order
        self.lookup = {}             # (ns, name_lower) -> Section
        self.base_dir = {}           # ns -> folder for relative filenames
        self.markers = Counter()     # which game importers the inis talk to
        self.children = {}           # ns -> path, inis that a master ini switches on
        others = {}                  # ns -> (path, sections, text)
        self.main_ns = self._load(self.path, others, main=True)
        for other in sorted(self.root.rglob("*.ini")):
            if other.resolve() != self.path and not other.name.lower().startswith("disabled"):
                self._load(other, others, main=False)
        self._adopt(others)

    def _adopt(self, others):
        """A merged mod's master ini only holds the variables; the models sit in
        inis that test them (`if $\\belle\\master\\swapvar == 3`). Run those too."""
        if any(is_override(s) and binds_buffers(s.body, self, s.ns) for s in self.sections):
            return
        token = f"\\{self.main_ns}\\"
        for ns, (path, sections, text) in others.items():
            if token in text and any(is_override(s) for s in sections):
                self.sections += sections
                self.children[ns] = path

    def _load(self, path, others, main):
        if path.stat().st_size > MAX_INI_BYTES:
            if main:
                raise ValueError(f"{path.name} is too large to be a mod ini")
            return ""
        data = path.read_bytes()
        for enc in ("utf-8-sig", "gb18030", "latin-1"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        for m in re.findall(r"\\(zzmi|gimi|srmi|himi|wwmi|efmi)(?:v\d+)?\\", text.lower()):
            self.markers[m] += 1
        ns = str(path.relative_to(self.root)).replace("/", "\\").lower()
        blocks, name, buf = [], None, []
        for line in text.splitlines():
            s = line.strip()
            m = re.match(r"\[([^\]]+)\]", s)
            if m:
                blocks.append((name, buf))
                name, buf = m.group(1).strip(), []
            elif name is None and s.lower().replace(" ", "").startswith("namespace="):
                ns = s.split("=", 1)[1].strip().lower()
            else:
                buf.append(line)
        blocks.append((name, buf))
        self.base_dir.setdefault(ns, path.parent)
        sections = []
        for name, buf in blocks:
            if name is None:
                continue
            sec = Section(name, ns, parse_body(buf))
            self.lookup.setdefault((ns, name.lower()), sec)
            sections.append(sec)
        if main:
            self.sections = sections
        else:
            others.setdefault(ns, (path, sections, text.lower()))
        return ns

    def find(self, name, ns):
        """Resolve `Prefix\\some\\namespace\\Name` or a local section name."""
        name = name.strip().lower()
        m = re.match(r"(resource|commandlist|customshader)\\(.+)\\([^\\]+)$", name)
        if m:
            return self.lookup.get((m.group(2), m.group(1) + m.group(3)))
        return self.lookup.get((ns, name))

    def resource_path(self, sec):
        """Path of a Resource's file; never outside the mod folder."""
        fn = sec.get("filename")
        if not fn:
            return None
        base = self.base_dir[sec.ns]
        p = base
        for part in fn.strip('"').replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            nxt = p / part
            if part != ".." and not nxt.exists() and p.is_dir():
                # Windows is case-insensitive, Linux/macOS may not be
                nxt = next((c for c in p.iterdir() if c.name.lower() == part.lower()), nxt)
            p = nxt
        p = p.resolve()
        if not p.is_relative_to(self.root):
            raise ValueError(f"[{sec.name}] points outside the mod folder: {fn}")
        return p


# ---------------------------------------------------------------- expressions

UNKNOWN = None
_TOKEN = re.compile(
    r"\s*(\d+\.?\d*(?:e[+-]?\d+)?|\.\d+|\$[\\\w.]*\w|[a-z_][\w\\.>-]*\w|[a-z_]"
    r"|===|!==|==|!=|<=|>=|&&|\|\||\*\*|//|[-+*/%<>!()])", re.I)
_PREC = [("||",), ("&&",), ("==", "!=", "===", "!=="), ("<", ">", "<=", ">="),
         ("+", "-"), ("*", "/", "//", "%"), ("**",)]


def evaluate(expr, variables):
    """Evaluate a condition; UNKNOWN when it depends on live game state."""
    toks, pos = [], 0
    expr = expr.split(";")[0].strip()
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m:
            return UNKNOWN
        toks.append(m.group(1).lower())
        pos = m.end()
    toks.append("")
    i = 0

    def unary():
        nonlocal i
        t = toks[i]
        i += 1
        if t == "!":
            v = unary()
            return UNKNOWN if v is UNKNOWN else float(not v)
        if t == "-":
            v = unary()
            return UNKNOWN if v is UNKNOWN else -v
        if t == "+":
            return unary()
        if t == "(":
            v = binary(0)
            if toks[i] != ")":
                raise ValueError
            i += 1
            return v
        if t and (t[0].isdigit() or t[0] == "."):
            return float(t)
        if t and (t[0] == "$" or t[0].isalpha() or t[0] == "_"):
            return variables.get(t, UNKNOWN)
        raise ValueError

    def binary(level):
        nonlocal i
        if level == len(_PREC):
            return unary()
        left = binary(level + 1)
        while toks[i] in _PREC[level]:
            op = toks[i]
            i += 1
            right = binary(level + 1)
            left = apply(op, left, right)
        return left

    def apply(op, a, b):
        if op == "&&":
            if a == 0 or b == 0:
                return 0.0
            return UNKNOWN if UNKNOWN in (a, b) else 1.0
        if op == "||":
            if a or b:
                return 1.0
            return UNKNOWN if UNKNOWN in (a, b) else 0.0
        if a is UNKNOWN or b is UNKNOWN:
            return UNKNOWN
        try:
            return float({
                "==": lambda: a == b, "===": lambda: a == b,
                "!=": lambda: a != b, "!==": lambda: a != b,
                "<": lambda: a < b, ">": lambda: a > b,
                "<=": lambda: a <= b, ">=": lambda: a >= b,
                "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                "/": lambda: a / b, "//": lambda: a // b, "%": lambda: a % b,
                "**": lambda: a ** b}[op]())
        except (ZeroDivisionError, OverflowError, TypeError):
            return UNKNOWN

    try:
        value = binary(0)
        return value if toks[i] == "" else UNKNOWN
    except (ValueError, RecursionError):
        return UNKNOWN


# ---------------------------------------------------------------- interpreter

@dataclass
class Draw:
    section: Section
    ib: Section
    count: int            # -1 = whole index buffer
    start: int
    base: int
    active: bool          # visible with the mod's default toggles
    label: str            # comment above the drawindexed (XXMI writes the mesh name)
    condition: str
    textures: dict
    vbs: dict


def is_override(sec):
    return sec.name.lower().startswith("textureoverride")


class Machine:
    """Executes sections for one assignment of toggle variables."""

    def __init__(self, ini, variables, all_draws):
        self.ini = ini
        self.vars = dict(variables)
        self.all_draws = all_draws
        self.reset()

    def reset(self):
        self.ib = None
        self.vbs = {}
        self.textures = {}
        self.alias = {}
        self.draws = []
        self.this = None

    def run(self, sec):
        self.sec = sec
        self._body(sec.body, sec.ns, True, "", 0)

    def _resource(self, value, ns):
        words = [w for w in value.split() if w.lower() not in ("ref", "copy", "reference", "copy_desc")]
        if not words or words[0].lower() == "null":
            return None
        name = words[0]
        seen = set()
        while True:
            sec = self.ini.find(name, ns)
            key = (sec.ns, sec.name.lower()) if sec else (ns, name.lower())
            if key in self.alias and key not in seen:
                seen.add(key)
                target = self.alias[key]
                if target is None:
                    return None
                name, ns = target.name, target.ns
                continue
            return sec

    def _body(self, body, ns, active, cond, depth):
        if depth > MAX_CALL_DEPTH:
            return
        for st in body:
            if st[0] == "if":
                self._if(st[1], ns, active, cond, depth)
            else:
                self._set(st[1], st[2], st[3], ns, active, cond, depth)

    def _if(self, chain, ns, active, cond, depth):
        taken = False
        # simplified copies for characters that are far away are not outfits
        lod = any(expr and re.search(r"(?i)\$lod_level\b", expr) for expr, _ in chain)
        for expr, body in chain:
            value = 1.0 if expr is None else evaluate(expr, scoped(self.vars, ns))
            # conditions on live game state: assume true
            hit = not taken and (value is UNKNOWN or bool(value))
            if hit or (self.all_draws and not lod and not binds_buffers(body, self.ini, ns)):
                self._body(body, ns, active and hit, expr or "else", depth + 1)
            taken = taken or hit

    def _set(self, key, value, comment, ns, active, cond, depth):
        if key.startswith("post "):
            return
        key = key.removeprefix("pre ")
        if key == "run":
            target = self.ini.find(value, ns)
            if target and target.name.lower().startswith("commandlist"):
                self._body(target.body, target.ns, active, cond, depth + 1)
        elif key.startswith("commandlist\\") and "callback" in key:
            # EFMI: hands our draw commands to its library, which runs them
            target = self.ini.find(re.sub(r"(?i)^ref\s+", "", value), ns)
            if target:
                self._body(target.body, target.ns, active, cond, depth + 1)
        elif key == "drawindexed":
            self._draw(value, comment, active, cond)
        elif key == "drawindexedinstanced":
            # count, INSTANCES, start, base, first instance
            v = [x.strip() for x in value.split(",")]
            if len(v) >= 4:
                self._draw(",".join((v[0], v[2], v[3])), comment, active, cond)
        elif not active:
            return
        elif key.startswith("$"):
            v = evaluate(value, scoped(self.vars, ns))
            if v is not UNKNOWN:
                self.vars[var_key(key, ns)] = v
        elif key == "ib":
            self.ib = self._resource(value, ns)
        elif re.fullmatch(r"vb\d+", key):
            res = self._resource(re.sub(r"(?i)\s+unless_null$", "", value), ns)
            # a buffer computed on the graphics card has no file: keep the original
            old = self.vbs.get(key)
            if res and (res.get("filename") or not (old and old.get("filename"))):
                self.vbs[key] = res
        elif key == "this":
            self.this = self._resource(value, ns)
            # HI3 part 2 and Star Rail weapons swap buffers this way
            if self.this and self.this.get("stride") and self.this.get("filename"):
                self.vbs["this"] = self.this
        elif key.startswith("resource"):
            target = self._resource(value, ns)
            m = re.fullmatch(r"resource\\(?:zzmi|gimi|srmi|himi|rabbitfx)\\(\w+)", key)
            if m:
                if target:
                    self.textures[_ALIASES.get(m.group(1), m.group(1))] = target
            else:
                sec = self.ini.find(key, ns)
                self.alias[(sec.ns, sec.name.lower()) if sec else (ns, key)] = target
        elif re.fullmatch(r"ps-t(\d+|\[\w+\])", key):
            res = self._resource(value, ns)
            if res:
                self.textures[key] = res

    def _draw(self, value, comment, active, cond):
        if self.ib is None:
            return
        if value.lower().startswith("auto"):
            count, start, base = -1, 0, 0
        else:
            try:
                nums = [int(float(x)) for x in value.split(",")]
            except ValueError:
                return
            count, start, base = (nums + [0, 0, 0])[:3]
            if count <= 0 or start < 0:
                return
        self.draws.append(Draw(self.sec, self.ib, count, start, base, active,
                               comment, cond, dict(self.textures), dict(self.vbs)))


_ALIASES = {"d": "diffuse", "n": "normalmap", "l": "lightmap", "m": "materialmap",
            "g": "glowmap", "w": "wenginefx"}


def var_key(name, ns):
    """Global key of a variable: `$ns\\name`, lower case."""
    name = name.lower().lstrip("$")
    if name.startswith("\\"):
        return "$" + name
    return f"$\\{ns}\\{name}"


class scoped:
    """Variable view that resolves local names inside a namespace."""

    def __init__(self, variables, ns):
        self.v, self.ns = variables, ns

    def get(self, name, default=None):
        return self.v.get(var_key(name, self.ns) if name.startswith("$") else name, default)


def walk(body):
    for st in body:
        if st[0] == "if":
            for _, sub in st[1]:
                yield from walk(sub)
        else:
            yield st


def binds_buffers(body, ini, ns, depth=0):
    """True if the statements (or anything they run) swap an ib or vb."""
    if depth > MAX_CALL_DEPTH:
        return False
    for _, key, value, _ in walk(body):
        if re.fullmatch(r"(pre )?(ib|vb\d+)", key):
            return True
        if key == "run":
            t = ini.find(value, ns)
            if t and binds_buffers(t.body, ini, t.ns, depth + 1):
                return True
    return False


def default_variables(ini):
    out = {}
    for (ns, name), sec in ini.lookup.items():
        if name != "constants":
            continue
        for _, key, value, _ in walk(sec.body):
            m = re.search(r"\$\S+$", key)
            if m:
                v = evaluate(value, scoped(out, ns))
                out[var_key(m.group(0), ns)] = 0.0 if v is UNKNOWN else v
    for key in out:
        name = key.rsplit("\\", 1)[-1]
        if is_state(name) and not name.startswith(_ZERO):
            out[key] = 1.0
    return out


# Not toggles: "the character is on screen", "the mod is loaded" (always true for
# us) and WWMI/EFMI bookkeeping (keeps its initial value)
_ZERO = ("lod_level", "state_id", "mod_id", "component_id", "shapekey")
_ONE = ("active", "mod_enabled", "object_detected")


def is_state(name):
    return name.startswith(_ONE + _ZERO)


def run_present(ini, variables):
    """WWMI/EFMI Tools compute the visibility of each object once per frame."""
    m = Machine(ini, variables, False)
    for sec in ini.sections:
        if sec.name.lower() == "present":
            m.run(sec)
    return {k: v if not is_state(k.rsplit("\\", 1)[-1]) else variables.get(k, v) for k, v in m.vars.items()}


def buffer_variants(ini, defaults):
    """Variable assignments that select different buffers (merged/toggled mods)."""
    values = {}

    def scan(body, ns, depth):
        if depth > MAX_CALL_DEPTH:
            return
        for st in body:
            if st[0] != "if":
                if st[1] == "run":
                    t = ini.find(st[2], ns)
                    if t:
                        scan(t.body, t.ns, depth + 1)
                continue
            if any(binds_buffers(b, ini, ns) for _, b in st[1]):
                for expr, _ in st[1]:
                    for var, num in re.findall(r"(\$[\\\w.]+)\s*={2,3}\s*(-?\d+(?:\.\d+)?)", expr or ""):
                        k = var_key(var, ns)
                        if k in defaults and not is_state(k.rsplit("\\", 1)[-1]):
                            values.setdefault(k, {defaults[k]: None})[float(num)] = None
            for _, b in st[1]:
                scan(b, ns, depth + 1)

    for sec in ini.sections:
        if is_override(sec):
            scan(sec.body, sec.ns, 0)
    combos = 1
    for v in values.values():
        combos *= len(v)
    if combos <= MAX_COMBOS:
        for combo in itertools.product(*values.values()):
            yield dict(zip(values, combo))
    else:  # too many: default look, then change one toggle at a time
        yield {k: defaults[k] for k in values}
        for k, vs in values.items():
            for v in vs:
                if v != defaults[k]:
                    yield {**{x: defaults[x] for x in values}, k: v}
