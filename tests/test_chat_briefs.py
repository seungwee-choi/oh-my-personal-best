"""Lint + loader tests for the `<Chat_Brief>` chat copies at the end of `agents/*.md`.

Run: python3 tests/test_chat_briefs.py  (stdlib only; no pytest required).

A single-call chat turn has no subagents, no state files, no slash commands and no
orchestrator. A brief that names any of them sends the model to a dead end: it refuses
"pending review", appends a JSON entry nobody records, tells the runner to type a command
the web has no box for, or "hands off" to a coach who never answers. Locked here:

1. The six coaching specialists carry an elite and a rhythm brief (safety: one brief for both).
2. No brief contains a dead-end token, and each fits its size budget — and the checkers
   themselves go red on an injected token / an oversized brief (in-test mutations).
3. The gaps the coach-team harness found (long-run share, weekly sum self-check, course
   claims only from course data) and the shared pain-stop sentence actually reach chat.
4. The loader never raises, and `## Chat brief` stays the file's last section so the
   subagent prompt (everything above it) is untouched.
"""
import io
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from apps.coach.chat_briefs import MODES, load_chat_briefs, parse_chat_briefs, strip_chat_briefs  # noqa: E402

AGENTS = os.path.join(ROOT, "agents")

#: The chat coaches. plan-critic (a review gate) and data-logger (plumbing) are not.
BRIEF_AGENTS = ("race-analyst", "plan-architect", "session-coach", "pace-strategist",
                "fuel-advisor", "physio-advisor")
#: One chat coach backed by two specialists — their briefs are injected together.
CADENCE = ("plan-architect", "session-coach")
#: Safety sits above the coaching mode (`design/18` §10-3): one brief serves both modes.
MODE_FREE = ("physio-advisor",)

MAX_CHARS = 2400            # ≈600 tokens
MAX_CADENCE_CHARS = 4800    # plan-architect + session-coach, per mode

#: Every non-safety brief carries this sentence verbatim, so a pain question routed to any
#: coach still stops load first.
PAIN_SENTENCE = ("If the runner mentions pain, injury, illness, dizziness or chest symptoms, stop "
                 "prescribing load: say rest or ease off first, and suggest a sports-medicine "
                 "professional when the pain is sharp, swollen, makes them limp, or involves the chest.")

#: Same string as tests/test_agent_prompts.py — the ONE 리듬런 structure.
RHYTHM_RUN_STRUCTURE = "편하게 10분 → (1분 조금 빠르게 + 2분 편하게) × 6 → 편하게 5분"

#: (label, pattern, a sample the pattern must catch). The samples double as mutations.
FORBIDDEN = (
    ("home path", r"OMPB_HOME", "read $OMPB_HOME first"),
    ("file extension", r"\.(?:jsonl?|md|py|csv|fit|html)\b", "check goal.json"),
    ("plan-state", r"plan-state", "update plan-state"),
    ("review gate", r"(?i)critic_approved|\bcritic\b|sign-off|pending review", "wait for the critic"),
    ("JSON output", r"(?i)\bjson\b|```", "append the JSON entry"),
    ("slash command", r"(?m)/pb-|(?:^|\s)/[A-Za-z]", "type /pb-setup"),
    ("tool name", r"\b(?:Write|Edit|MultiEdit|Read|Task|Bash|Glob|Grep|NotebookEdit)\b", "use the Task tool"),
    ("code identifier", r"\b[a-z0-9]+_[a-z0-9_]+\b", "check injury_snapshot"),
    ("hand-off", r"(?i)\bhand[\s-]?off\b|\bdefer(?:s|red)? to\b|\broute (?:it |this )?to\b"
                 r"|\bpass (?:it|this) (?:on )?to\b", "I will hand off the plan"),
    ("orchestration", r"(?i)\borchestrator\b|\bsub-?agents?\b|\bspecialists?\b", "ask the orchestrator"),
    ("full-prompt reference", r"\b(?:Method|Step|Phase) \d|Agent_Prompt|Success_Criteria|coach-mode",
     "as in Method 4"),
)


def _specialists():
    return sorted(f[:-3] for f in os.listdir(AGENTS) if f.endswith(".md"))


def _read(name):
    with io.open(os.path.join(AGENTS, name + ".md"), encoding="utf-8") as fh:
        return fh.read()


def _flat(text):
    return " ".join(text.split())


def _violations(text):
    """Labels of every dead-end token in ``text``. Specialist names match in any spelling
    (``plan-critic``, ``Plan Critic``, ``PlanCritic``)."""
    out = [label for label, pat, _ in FORBIDDEN if re.search(pat, text)]
    squashed = re.sub(r"[\s_-]+", "", text.lower())
    out += ["name:" + n for n in _specialists() if n.replace("-", "") in squashed]
    return out


def _size_problems(briefs):
    probs = []
    for name in BRIEF_AGENTS:
        if name in CADENCE:
            continue
        for mode in MODES:
            if len(briefs[name][mode]) > MAX_CHARS:
                probs.append(f"{name}/{mode}: {len(briefs[name][mode])} > {MAX_CHARS}")
    for mode in MODES:
        total = sum(len(briefs[a][mode]) for a in CADENCE)
        if total > MAX_CADENCE_CHARS:
            probs.append(f"cadence/{mode}: {total} > {MAX_CADENCE_CHARS}")
    return probs


def _write(dirpath, name, text, raw=None):
    path = os.path.join(dirpath, name + ".md")
    with open(path, "wb") as fh:
        fh.write(raw if raw is not None else text.encode("utf-8"))


_HEAD = "---\nname: x\nmodel: sonnet\n---\n\n<Agent_Prompt>\n  body\n</Agent_Prompt>\n"
_SECTION = "\n---\n\n## Chat brief\n\nguard\n\n"


# ── 1. presence ───────────────────────────────────────────────────────────────

def test_every_chat_coach_has_both_briefs():
    briefs = load_chat_briefs()
    for name in BRIEF_AGENTS:
        for mode in MODES:
            assert briefs[name][mode], f"{name}.md has no {mode} chat brief"


def test_review_gate_and_logger_have_no_brief():
    briefs = load_chat_briefs()
    for name in set(_specialists()) - set(BRIEF_AGENTS):
        assert briefs[name] == {"elite": "", "rhythm": ""}, name


def test_safety_brief_does_not_branch_on_mode():
    for name in MODE_FREE:
        text = _read(name)
        assert text.count("<Chat_Brief ") == 1, f"{name}.md must carry ONE brief for both modes"
        assert '<Chat_Brief mode="elite rhythm">' in text, name
        b = load_chat_briefs()[name]
        assert b["elite"] == b["rhythm"], name


# ── 2. dead-end tokens and size ───────────────────────────────────────────────

def test_briefs_are_free_of_dead_end_tokens():
    for name, b in load_chat_briefs().items():
        for mode in MODES:
            bad = _violations(b[mode])
            assert not bad, f"{name}/{mode} brief contains {bad}"


def test_checker_catches_each_injected_token():
    """Mutation: inject one forbidden token into a clean brief → the checker must go red."""
    clean = load_chat_briefs()["session-coach"]["elite"]
    assert not _violations(clean)
    for label, _pat, sample in FORBIDDEN:
        assert label in _violations(clean + "\n- " + sample), f"checker missed {label}: {sample!r}"
    for name in _specialists():
        for spelling in (name, name.replace("-", " ").title(), name.replace("-", " ").title().replace(" ", "")):
            assert "name:" + name in _violations(clean + " Ask " + spelling + "."), spelling


def test_briefs_fit_their_size_budget():
    assert not _size_problems(load_chat_briefs())


def test_size_check_catches_an_oversized_brief():
    """Mutation: one brief over 2,400 chars, or the cadence pair over 4,800 → red."""
    briefs = {n: dict(b) for n, b in load_chat_briefs().items()}
    briefs["fuel-advisor"]["elite"] = "x" * (MAX_CHARS + 1)
    assert any(p.startswith("fuel-advisor/elite") for p in _size_problems(briefs))
    briefs = {n: dict(b) for n, b in load_chat_briefs().items()}
    briefs["plan-architect"]["rhythm"] = "x" * (MAX_CADENCE_CHARS - len(briefs["session-coach"]["rhythm"]) + 1)
    assert any(p.startswith("cadence/rhythm") for p in _size_problems(briefs))


# ── 3. what must reach chat ───────────────────────────────────────────────────

def test_non_safety_briefs_carry_the_pain_stop_sentence():
    briefs = load_chat_briefs()
    for name in BRIEF_AGENTS:
        if name in MODE_FREE:
            continue
        for mode in MODES:
            assert PAIN_SENTENCE in _flat(briefs[name][mode]), f"{name}/{mode} lacks the pain-stop sentence"


def test_cadence_pair_carries_load_caps_and_the_sum_check():
    briefs = load_chat_briefs()
    elite = _flat(briefs["plan-architect"]["elite"] + "\n" + briefs["session-coach"]["elite"])
    assert "Weekly volume rises at most ~10% a week" in elite
    assert "one long run stays ≤ ~40% of that week's total" in elite
    assert "hold it rather than lengthen it" in elite
    assert "The total you state must be the actual sum of the days" in elite
    assert "never relabel the total" in elite
    rhythm = _flat(briefs["plan-architect"]["rhythm"] + "\n" + briefs["session-coach"]["rhythm"])
    assert "last week's ACTUAL km + max(2 km, 10%)" in rhythm
    assert "40% of the week" in rhythm
    assert "the total you state is the actual sum of the days" in rhythm
    assert RHYTHM_RUN_STRUCTURE in rhythm
    for name in CADENCE:  # one coach in chat: the proposal rule, never "it has been changed"
        for mode in MODES:
            assert "only after the runner agrees" in _flat(briefs[name][mode]) or \
                "proposal until the runner agrees" in _flat(briefs[name][mode]), f"{name}/{mode}"


def test_pacer_grounds_the_course_and_never_banks_time():
    b = load_chat_briefs()["pace-strategist"]
    elite, rhythm = _flat(b["elite"]), _flat(b["rhythm"])
    assert "Describe the course only as far as the course data given goes." in elite
    assert "A segment it does not cover is unknown" in elite
    assert "Never pre-pay it by running the km before the climb faster" in elite
    assert "only what the course data given shows" in rhythm
    assert 'never "bank" time early' in rhythm
    for text in (elite, rhythm):
        assert "never a single time" in text or "a band instead of one time" in text


# ── 4. loader and section placement ───────────────────────────────────────────

def test_chat_section_is_last_and_stripped_from_the_subagent_body():
    for name in BRIEF_AGENTS:
        text = _read(name)
        assert text.count("\n## Chat brief\n") == 1, name
        assert text.rstrip().endswith("</Chat_Brief>"), f"{name}.md: ## Chat brief must be the last section"
        head = strip_chat_briefs(text)
        assert "Chat_Brief" not in head and "## Chat brief" not in head, name
        assert not head.rstrip().endswith("---"), name
    plain = "no section here\n\n---\n\n## Other\n"
    assert strip_chat_briefs(plain) == plain


def test_load_agents_keeps_the_chat_section_out_of_the_subagent_prompt():
    """The subagent prompt is everything ABOVE `## Chat brief` — exactly what it was before
    briefs existed. Uses the real Agent SDK when installed, a minimal stand-in otherwise."""
    import importlib
    import importlib.util
    import types
    stub = importlib.util.find_spec("claude_agent_sdk") is None
    if stub:
        fake = types.ModuleType("claude_agent_sdk")

        class AgentDefinition:  # only the attributes load_agents sets
            def __init__(self, **kw):
                self.__dict__.update(kw)

        fake.AgentDefinition = AgentDefinition
        sys.modules["claude_agent_sdk"] = fake
    try:
        sys.modules.pop("apps.coach.agents", None)
        loaded = importlib.import_module("apps.coach.agents").load_agents()
        for name in _specialists():
            prompt = loaded[name].prompt
            assert "Chat_Brief" not in prompt and "## Chat brief" not in prompt, name
            assert prompt == strip_chat_briefs(_read(name).split("---", 2)[2].strip()), name
    finally:
        if stub:
            sys.modules.pop("claude_agent_sdk", None)
            sys.modules.pop("apps.coach.agents", None)


def test_loader_defaults_to_the_repo_agents():
    assert sorted(load_chat_briefs()) == _specialists()


def test_loader_never_raises_and_blanks_broken_blocks():
    d = tempfile.mkdtemp()
    try:
        assert load_chat_briefs(os.path.join(d, "missing")) == {}
        _write(d, "none", _HEAD)
        _write(d, "ok", _HEAD + _SECTION + '<Chat_Brief mode="elite">\nE\n</Chat_Brief>\n\n'
               '<Chat_Brief mode="rhythm">\nR\n</Chat_Brief>\n')
        _write(d, "both", _HEAD + _SECTION + '<Chat_Brief mode="elite rhythm">\nS\n</Chat_Brief>\n')
        _write(d, "unclosed", _HEAD + _SECTION + '<Chat_Brief mode="elite">\nE\n\n'
               '<Chat_Brief mode="rhythm">\nR\n</Chat_Brief>\n')
        _write(d, "dup", _HEAD + _SECTION + '<Chat_Brief mode="elite">\nA\n</Chat_Brief>\n'
               '<Chat_Brief mode="elite">\nB\n</Chat_Brief>\n')
        _write(d, "empty", _HEAD + _SECTION + '<Chat_Brief mode="elite">\n\n</Chat_Brief>\n')
        _write(d, "outside", _HEAD + '<Chat_Brief mode="elite">\nE\n</Chat_Brief>\n')
        _write(d, "unknown", _HEAD + _SECTION + '<Chat_Brief mode="turbo">\nT\n</Chat_Brief>\n')
        _write(d, "badbytes", "", raw=b"---\nname: x\n---\n\xff\xfe\xfa")
        got = load_chat_briefs(d)
        assert got["none"] == {"elite": "", "rhythm": ""}
        assert got["ok"] == {"elite": "E", "rhythm": "R"}
        assert got["both"] == {"elite": "S", "rhythm": "S"}
        assert got["unclosed"] == {"elite": "", "rhythm": "R"}, got["unclosed"]
        assert got["dup"]["elite"] == ""
        assert got["empty"]["elite"] == ""
        assert got["outside"] == {"elite": "", "rhythm": ""}, "blocks outside ## Chat brief are not briefs"
        assert got["unknown"] == {"elite": "", "rhythm": ""}
        assert got["badbytes"] == {"elite": "", "rhythm": ""}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_parse_ignores_text_without_a_section():
    assert parse_chat_briefs("") == {"elite": "", "rhythm": ""}
    assert parse_chat_briefs('<Chat_Brief mode="elite">\nE\n</Chat_Brief>') == {"elite": "", "rhythm": ""}


if __name__ == "__main__":
    passed = failed = 0
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            try:
                _fn()
                print(f"  PASS  {_name}")
                passed += 1
            except Exception as exc:  # noqa: BLE001
                import traceback
                print(f"  FAIL  {_name}: {exc}")
                traceback.print_exc()
                failed += 1
    print(f"\nchat_briefs: {passed} passed, {failed} failed")
    if failed:
        raise SystemExit(1)
