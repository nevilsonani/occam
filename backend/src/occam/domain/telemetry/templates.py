"""Log template mining.

Turns a stream of log lines into a small set of patterns. This is the technique
that makes an incident window fit in a context window at all (ADR-003), and
more importantly it is what makes *novelty* computable: a template present in
the incident and absent from the baseline is the strongest single lead in root-
cause analysis, and it is invisible if you are sampling raw lines.

The algorithm is a fixed-depth parse tree in the style of Drain:

    1. Mask the obvious variables -- numbers, hex, uuids, ips, paths, quoted
       strings -- before anything else looks at the line.
    2. Bucket by token count. Lines of different lengths are never the same
       template, and checking that first makes the search cheap.
    3. Descend a tree of fixed depth, keyed on the leading tokens. Those are
       usually the stable part of a log line ("failed to connect ...").
    4. At the leaf, compare against the templates already there. Above the
       similarity threshold, merge: differing positions become wildcards.

Step 3 is where plain Drain is not good enough here, and this implementation
diverges. The tree assumes the leading tokens are stable, but plenty of real
log lines put a variable early -- `job alpha failed on worker` versus
`job beta failed on worker`. Drain files those under different branches and
never compares them, so they become two templates. For a *search* index that is
merely untidy. For novelty detection it is actively harmful: when `job gamma`
fails for the first time, a template nobody has seen before appears, and the
system reports a brand-new error signature when nothing new has happened.

So on a leaf miss, this miner falls back to a bounded scan of the whole
length bucket before minting a new template. The fast path stays O(1); the scan
runs only for lines that did not match their own leaf, and is capped so a
pathological corpus cannot turn mining into a quadratic cost on the ingest
path.

Why not cluster embeddings instead? Because this has to be deterministic and
explainable. An engineer looking at a template needs to see why two lines
merged, and "the fourth token differed so it became a wildcard" is an answer.
"Their cosine similarity was 0.83" is not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

WILDCARD = "<*>"
_MAX_TOKENS = 128
_DEFAULT_FALLBACK_SCAN = 64

# Ordered: the first pattern that matches a token wins. Most specific first, so
# a UUID is masked as a UUID rather than partially as hex.
_MASKS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("uuid", re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")),
    ("ip", re.compile(r"^\d{1,3}(\.\d{1,3}){3}(:\d+)?$")),
    ("duration", re.compile(r"^\d+(\.\d+)?(ns|us|ms|s|m|h)$")),
    ("size", re.compile(r"^\d+(\.\d+)?(B|KB|MB|GB|TB|KiB|MiB|GiB)$")),
    ("hex", re.compile(r"^0x[0-9a-fA-F]+$")),
    ("number", re.compile(r"^[+-]?\d+(\.\d+)?%?$")),
    ("path", re.compile(r"^/[\w./\-]*$")),
    ("url", re.compile(r"^[a-z][a-z0-9+.\-]*://\S+$")),
    ("hexblob", re.compile(r"^[0-9a-fA-F]{16,}$")),
    ("id", re.compile(r"^[a-z]{2,5}_[0-9A-Z]{20,}$")),
)

# Applied to the whole line before tokenising, for things that contain spaces.
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")

# `latency=350` and `timeout: 30` are assignments; `10.0.1.17:5432` is not.
# Requiring a letter or underscore immediately before the separator is what
# distinguishes them -- without it this fires on the colon in host:port, masks
# only the port, and leaves a half-masked token that the IP pattern can no
# longer recognise.
_KEY_VALUE_NUMBER = re.compile(r"(?<=[A-Za-z_])([=:])\s*[+-]?\d+(?:\.\d+)?")


def mask_line(line: str) -> str:
    """Replace whole-line variable shapes before tokenising."""
    masked = _QUOTED.sub(WILDCARD, line)
    return _KEY_VALUE_NUMBER.sub(lambda m: f"{m.group(1)}{WILDCARD}", masked)


def tokenise(line: str) -> list[str]:
    """Split into tokens and mask the variable ones.

    Truncated at a fixed count: a log line carrying a megabyte of serialised
    payload is attacker-influenced input on the ingest path, and the cost of
    mining it must not scale with its length.
    """
    tokens = mask_line(line).split()
    if len(tokens) > _MAX_TOKENS:
        tokens = tokens[:_MAX_TOKENS]
    return [_mask_token(token) for token in tokens]


def _mask_token(token: str) -> str:
    if token == WILDCARD:
        return token
    bare = token.strip(",;()[]{}")
    if not bare:
        return token
    for _, pattern in _MASKS:
        if pattern.match(bare):
            return WILDCARD
    return token


@dataclass(slots=True)
class Template:
    """A mined pattern and the lines it has absorbed."""

    template_id: str
    tokens: list[str]
    count: int = 0
    example: str = ""

    @property
    def text(self) -> str:
        return " ".join(self.tokens)

    @property
    def wildcard_ratio(self) -> float:
        """How much of the template is variable.

        A template that is almost entirely wildcards has over-merged and no
        longer identifies anything. Reported as a quality metric rather than
        silently tolerated.
        """
        if not self.tokens:
            return 0.0
        return sum(1 for token in self.tokens if token == WILDCARD) / len(self.tokens)

    def similarity(self, tokens: list[str]) -> float:
        """Fraction of positions that agree.

        Only defined for equal-length token lists, which length bucketing
        guarantees. A wildcard position in the stored template matches anything
        -- it has already absorbed variation there, so counting it as a
        mismatch would prevent the template from ever matching again.
        """
        if not self.tokens or len(self.tokens) != len(tokens):
            return 0.0
        agree = sum(
            1
            for mine, theirs in zip(self.tokens, tokens, strict=True)
            if mine in (theirs, WILDCARD)
        )
        return agree / len(self.tokens)

    def merge(self, tokens: list[str]) -> bool:
        """Absorb a line, widening to wildcards where it differs.

        Returns whether the pattern actually changed, so callers can persist
        only on change rather than on every matched line.
        """
        changed = False
        for index, (mine, theirs) in enumerate(zip(self.tokens, tokens, strict=True)):
            if mine != theirs and mine != WILDCARD:
                self.tokens[index] = WILDCARD
                changed = True
        self.count += 1
        return changed


@dataclass(slots=True)
class _Node:
    children: dict[str, _Node] = field(default_factory=dict)
    templates: list[Template] = field(default_factory=list)


class TemplateMiner:
    """Mines templates from a stream of log lines.

    Not thread-safe and not shared: ingest constructs one per batch, seeded
    with the templates already known for that service, so two concurrent
    batches cannot interleave into the same tree.
    """

    def __init__(
        self,
        *,
        similarity_threshold: float = 0.5,
        max_depth: int = 4,
        max_children: int = 100,
        fallback_scan: int = _DEFAULT_FALLBACK_SCAN,
    ) -> None:
        if not 0.0 < similarity_threshold <= 1.0:
            raise ValueError("similarity threshold must be in (0, 1]")
        if max_depth < 1:
            raise ValueError("max depth must be at least 1")
        self.similarity_threshold = similarity_threshold
        self.max_depth = max_depth
        self.max_children = max_children
        self.fallback_scan = fallback_scan
        self._root: dict[int, _Node] = {}
        self._by_length: dict[int, list[Template]] = {}
        self._templates: dict[str, Template] = {}
        self._next_ordinal = 0

    # -- Public API ---------------------------------------------------------

    @property
    def templates(self) -> list[Template]:
        return list(self._templates.values())

    def seed(self, templates: list[Template]) -> None:
        """Pre-populate with templates already mined for this service.

        Without this, every ingest batch would mint fresh ids for patterns that
        already exist, and novelty detection -- which is the entire point --
        would report every template as new on every batch.
        """
        for template in templates:
            self._register(template)
            self._next_ordinal = max(self._next_ordinal, _ordinal_of(template.template_id) + 1)

    def add(self, line: str) -> Template:
        """Mine one line, returning the template it belongs to."""
        tokens = tokenise(line) or [WILDCARD]

        node = self._descend(tokens, create=True)
        assert node is not None  # create=True always yields a node

        matched = self._best_match(node.templates, tokens)
        if matched is None:
            # Leaf miss. Before minting a new template -- which would show up
            # downstream as a brand-new error signature -- check whether this
            # line belongs to a template that the tree filed under a different
            # prefix. See the module docstring.
            matched = self._scan_length_bucket(tokens, exclude=node.templates)

        if matched is not None:
            matched.merge(tokens)
            if not matched.example:
                matched.example = line
            return matched

        template = Template(
            template_id=self._mint_id(),
            tokens=list(tokens),
            count=1,
            example=line,
        )
        node.templates.append(template)
        self._templates[template.template_id] = template
        self._by_length.setdefault(len(tokens), []).append(template)
        return template

    def match(self, line: str) -> Template | None:
        """Find the template for a line without creating one.

        Used by query paths, which must not mutate the template set: a search
        for an error that has never been seen should return nothing, not invent
        a template whose count is zero.
        """
        tokens = tokenise(line)
        if not tokens:
            return None
        node = self._descend(tokens, create=False)
        if node is not None:
            found = self._best_match(node.templates, tokens)
            if found is not None:
                return found
        return self._scan_length_bucket(tokens, exclude=[])

    # -- Matching -----------------------------------------------------------

    def _best_match(self, candidates: list[Template], tokens: list[str]) -> Template | None:
        best: Template | None = None
        best_score = 0.0
        for template in candidates:
            score = template.similarity(tokens)
            if score >= self.similarity_threshold and score > best_score:
                best, best_score = template, score
        return best

    def _scan_length_bucket(
        self, tokens: list[str], *, exclude: list[Template]
    ) -> Template | None:
        """Bounded scan across every template of this token count.

        Capped at `fallback_scan` so a corpus engineered to miss every leaf
        cannot make ingest quadratic. Hitting the cap means some merges are
        missed, which costs recall on an already-rare path -- the right thing
        to trade away to keep a bound on the hot path.
        """
        if self.fallback_scan <= 0:
            return None
        bucket = self._by_length.get(len(tokens))
        if not bucket:
            return None
        excluded = {id(template) for template in exclude}
        candidates = [t for t in bucket if id(t) not in excluded][: self.fallback_scan]
        return self._best_match(candidates, tokens)

    # -- Tree ---------------------------------------------------------------

    def _descend(self, tokens: list[str], *, create: bool) -> _Node | None:
        length = len(tokens)
        node = self._root.get(length)
        if node is None:
            if not create:
                return None
            node = _Node()
            self._root[length] = node

        for token in tokens[: self.max_depth]:
            # A token that is itself variable makes a useless tree key -- every
            # distinct value would become a branch -- so variable positions all
            # share one child.
            key = WILDCARD if token == WILDCARD else token
            child = node.children.get(key)
            if child is None:
                if not create:
                    # Fall back to the wildcard branch: a line whose third
                    # token is novel still belongs with its siblings.
                    child = node.children.get(WILDCARD)
                    if child is None:
                        return None
                elif len(node.children) >= self.max_children:
                    # Bounded fan-out. A service that logs a distinct second
                    # token per request would otherwise grow a branch per
                    # request and turn the tree into a list.
                    child = node.children.setdefault(WILDCARD, _Node())
                else:
                    child = _Node()
                    node.children[key] = child
            node = child
        return node

    def _register(self, template: Template) -> None:
        node = self._root.setdefault(len(template.tokens), _Node())
        for token in template.tokens[: self.max_depth]:
            key = WILDCARD if token == WILDCARD else token
            node = node.children.setdefault(key, _Node())
        node.templates.append(template)
        self._templates[template.template_id] = template
        self._by_length.setdefault(len(template.tokens), []).append(template)

    def _mint_id(self) -> str:
        ordinal = self._next_ordinal
        self._next_ordinal += 1
        return f"t{ordinal:05d}"


def _ordinal_of(template_id: str) -> int:
    try:
        return int(template_id.lstrip("t"))
    except ValueError:
        return 0


def compression_ratio(line_count: int, template_count: int) -> float:
    """Lines per template. Reported by the evaluation harness, not assumed."""
    if template_count <= 0:
        return 0.0
    return line_count / template_count
