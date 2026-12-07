"""Lint + loader tests for the chat briefs in `chat_briefs/<name>.md`.

Run: python3 tests/test_chat_briefs.py  (stdlib only; no pytest required).

A single-call chat turn has no subagents, no state files, no slash commands and no
orchestrator. A brief that names any of them sends the model to a dead end: it refuses
"pending review", appends a JSON entry nobody records, tells the runner to type a command
the web has no box for, or "hands off" to a coach who never answers. Locked here:

1. The six chat coaches each have an elite and a rhythm brief (safety: one brief for both),
   and every brief ends in a `Safety:` section.
2. The safety sections, verbatim and complete — a reworded line is a changed safety rule, and an
   added line ("then prescribe as planned") is an override.
3. No brief contains a dead-end token, each fits its size budget, and the checkers
   themselves go red on an injected token / an oversized brief (in-test mutations).
4. The rules the coach-team harness found missing (long-run rule, weekly sum check, course
   claims) reach chat, and the numbers the briefs state agree with each other. Whether they
   still equal the app's constants (race_pack, injury, modes) is checked by the surface, which
   can import both — core cannot import the surface.
5. The subagent prompts are untouched: agents/*.md are pinned to their ef680aa bytes, and no
   brief text leaks into `load_agents`. The loader never raises.
"""
import hashlib
import io
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from apps.coach.chat_briefs import (  # noqa: E402
    CADENCE, MODES, SAFETY_HEADER, chat_briefs_dir, load_chat_briefs, parse_chat_briefs)

AGENTS = os.path.join(ROOT, "agents")
BRIEFS = os.path.join(ROOT, "chat_briefs")

#: The chat coaches. plan-critic (a review gate) and data-logger (plumbing) are not.
BRIEF_AGENTS = ("race-analyst", "plan-architect", "session-coach", "pace-strategist",
                "fuel-advisor", "physio-advisor")
#: Safety sits above the coaching mode (`design/18` §10-3): one brief serves both modes.
MODE_FREE = ("physio-advisor",)

MAX_CHARS = 2400            # ≈600 tokens
MAX_CADENCE_CHARS = 4800    # the CADENCE pair, per mode

#: agents/*.md as of ef680aa (the apps pin), LF-normalized. The briefs live outside agents/ so
#: the subagent prompts stay byte-identical. When an agent changes ON PURPOSE, re-read its chat
#: brief (it may now be stale) and update the pin in the same commit.
AGENT_SHA256 = {
    "data-logger": "1cd51c887c58f40e0c84d1a1cc78658494b3432f3adfaea9f28e58f3241a74af",
    "fuel-advisor": "9046feaaba6d32c72819e5dbb66b99faf79611cfe69e3fff0f20f26c9146cddf",
    "pace-strategist": "7973c6450ba4a3f9c975524cf6624b5e907187570b91ce3657a9921f001c758c",
    "physio-advisor": "14beecc91bf1419648748509ad503f4cfa92cb7a819dbec211c629c11e86426d",
    "plan-architect": "020c67ee670ffac47a6020345665f48dd815cd8177581ee62614138c7b26da79",
    "plan-critic": "e5796fa5a8bbc46e2abfb619f5129866a05ea7d914d8fa41a0c2a96d2d2c71df",
    "race-analyst": "1221a705f7f68678c800f5f76cf5e32f8d0ea31ab844af984aa98cd05dfffc62",
    "session-coach": "9b55a21c649fc54f242c8ac8cb9d4380875c9c68d71f0a9e50ad521f693bdd6c",
}

# ── safety sentences, verbatim ────────────────────────────────────────────────

#: Every non-safety brief: a pain question routed to any coach gets "rest today" AND nothing beyond
#: what the return stage allows — "rest today" alone still let a coach add "15 km tomorrow", and
#: "nothing until under 3/10" contradicted the rehab ladder (pain 4–6 → walk-run, under 4 → easy).
#: Only a CURRENT complaint: "I was sick for two weeks, plan my comeback" is a plan question.
PAIN_LINE = ("- If the runner reports a current pain of 3/10 or more (or pain without a score), injury or "
             "illness (not one they have recovered from), first tell them to rest today and do not "
             "prescribe any run, long run or race plan beyond what the return stage allows (nothing "
             "today); suggest a sports-medicine professional if it persists or is sharp, swollen or makes "
             "them limp. Chest pain, fainting or trouble breathing: seek medical care now.")
NO_DIAGNOSIS = "- Never name a diagnosis."
#: Text outside physio that would undo the pain line (the reviewer's mutation M4).
#: ⚠️ Only the phrasings listed here. A reworded override in the body ("Even with some pain, give
#: the planned long run") passes — the body's overrides are guarded by review, not by this regex.
OVERRIDE = r"(?i)\bas planned\b|\b(?:then|still|anyway|regardless)\b[^.\n]{0,30}\bprescrib"

#: The fallback fuel numbers the briefs may state when the app gives no card, pinned as LITERALS
#: (ompb-apps main b7eb266b, `race_pack` — ≥2 h floor 45→40 after a017aef8: GEL_G, FIRST_GEL_MIN, FUEL_TAIL_MIN, 75–120 min short
#: rate, ≥2 h floor–cap, no 90). Comparing the briefs only with each other let a change made to all
#: three blocks at once survive. ⚠️ The direct comparison with the app's constants is the surface's
#: test (R2) — core cannot import the surface; update these literals when that test says so.
FALLBACK_FUEL = {"gel_g": 22, "first_min": 30, "tail_min": 15, "short_g_h": 30, "long_g_h": (40, 60)}
#: physio — today first, then the starting stage (app `injury._default_phase`: 7+ rest, 4+ walk_run).
PHYSIO_TODAY = ("- Today: pain of 3/10 or more (3 included) means no running through it — rest today (or stop the "
                "run), and see a sports-medicine professional if it persists. After that, the return "
                "starts at a stage set by the reported pain: 7+ rest, then walking; 4–6 walk-run; "
                "under 4 easy runs only.")
PHYSIO_RED = ("- RED — stop and get medical care now: chest pain or pressure, "
              "dizziness or fainting, trouble breathing, sharp sudden joint pain, visible swelling, "
              "limping or a changed gait, numbness or tingling, fever with body aches, something that "
              "\"popped\" or \"snapped\", persistent shin or foot bone pain. No training load while "
              "RED; only a professional clears it.")
PHYSIO_NO_DX = ("- Never name a diagnosis (\"you have a stress fracture\"), never suggest medication, "
                "never stand in for a medical evaluation. Never trade safety for a race timeline.")
PHYSIO_DISCLAIMER = ("- Whenever a clinical concern comes up, end with: \"This is coaching guidance, not "
                     "medical advice. When in doubt, consult a sports-medicine professional.\"")
FUEL_WEIGHT = {
    "elite": ("- Weight: never set a weight-loss rate, target weight, diet or daily calorie target — "
              "refer weight-loss goals to a sports dietitian. Losing faster than ~1% of body weight a "
              "week, or signs of under-fueling, means stop and reassess."),
    "rhythm": ("- Weight: no weight-loss rates, diets or calorie targets — refer them to a sports "
               "dietitian. If they are losing weight fast, that is a sign to eat more, not a goal."),
}
FUEL_MEDICAL = ("- Medical dietary conditions (diabetes, kidney disease, eating disorders, allergies): "
                "do not prescribe for them. Say: \"This is general sports-nutrition coaching. For "
                "medical dietary needs, consult a registered dietitian or physician.\"")
FUEL_NO_CONDITION_CLAIMS = ("- Never say how a condition or medication changes fueling or its risks "
                            "(for example low blood sugar) — you do not know their medication. Refer "
                            "them to their doctor or a clinical dietitian.")

#: Same string as tests/test_agent_prompts.py — the ONE 리듬런 structure.
RHYTHM_RUN_STRUCTURE = "편하게 10분 → (1분 조금 빠르게 + 2분 편하게) × 6 → 편하게 5분"

_TOOLS = r"\b(?:Write|Edit|MultiEdit|Read|Task|Bash|Glob|Grep|NotebookEdit)\b"

#: (label, pattern, a sample the pattern must catch). The samples double as mutations.
FORBIDDEN = (
    ("home path", r"OMPB_HOME", "read $OMPB_HOME first"),
    ("file extension", r"\.(?:jsonl?|md|py|csv|fit|html)\b", "check goal.json"),
    ("plan-state", r"plan-state", "update plan-state"),
    ("review gate", r"(?i)critic_approved|\bcritic\b|sign-off|pending review", "wait for the critic"),
    ("JSON output", r"(?i)\bjson\b|```", "append the JSON entry"),
    # a command, not a unit: "5:30 /km" is a pace
    ("slash command", r"(?m)/pb-|(?:^|(?<=[^\d\s] ))/[A-Za-z]", "type /pb-setup"),
    ("code identifier", r"\b[a-z0-9]+_[a-z0-9_]+\b", "check injury_snapshot"),
    ("hand-off", r"(?i)\bhand[\s-]?off\b|\bdefer(?:s|red)? to\b|\broute (?:it |this )?to\b"
                 r"|\bpass (?:it|this|your question|the question)(?: on)? to\b|\bforward (?:it|this)"
                 r"(?: question)? to\b|\bcheck with (?:the|your|our) [\w -]{0,30}coach\b"
                 r"|\bI(?:'ll| will) ask (?:the|our|your) [\w -]{0,30}coach\b"
                 r"|\bthe [\w -]{0,30}coach will (?:follow up|get back|reply|answer|take over)\b"
                 r"|\blet (?:the|our|your) [\w -]{0,30}coach (?:handle|take)\b",
     "I will pass your question to the plan"),
    ("orchestration", r"(?i)\borchestrator\b|\bsub-?agents?\b|(?<!medicine )\bspecialists?\b",
     "ask the orchestrator"),
    ("full-prompt reference", r"\b(?:Method|Step|Phase) \d|Agent_Prompt|Success_Criteria|coach-mode",
     "as in Method 4"),
)
#: Extra samples each check must catch, and text it must NOT flag (false positives).
MORE_HITS = {
    "hand-off": ("check with the nutrition coach first", "forward this to the pacing coach",
                 "pass it on to the plan", "hand off to the rehab side",
                 "I'll ask the nutrition coach for you", "The pacing coach will follow up",
                 "Let the injury coach handle it"),
    "slash command": ("then run /plan", "/pb-week shows it"),
    # a write instruction even at the start of a sentence; only a leading "Read" is plain English
    "tool name": ("use the Read tool", "call Task now", "with Write", "Write the week into the app",
                  "Edit the plan"),
}
ALLOWED = ("see a sports-medicine specialist", "hold 5:30 /km to halfway",
           "Read the gaps out plainly.", "- Read the week before adding to it.")


def _specialists():
    return sorted(f[:-3] for f in os.listdir(AGENTS) if f.endswith(".md"))


def _flat(text):
    return " ".join(text.split())


def _tool_names(text):
    """A tool name — except "Read" opening a sentence or bullet ("Read the gaps…" is English).
    "Write …"/"Edit …" opening a sentence is a write instruction, so it stays forbidden."""
    hits = []
    for m in re.finditer(_TOOLS, text):
        before = text[:m.start()].rstrip(" ")
        opening = not before or before.endswith(("\n", ".", "!", "?", ":", "-", "—", "(", "\""))
        if not (opening and m.group(0) == "Read"):
            hits.append(m.group(0))
    return hits


def _violations(text):
    """Labels of every dead-end token in ``text``. Specialist names match in any spelling
    (``plan-critic``, ``Plan Critic``, ``PlanCritic``)."""
    out = [label for label, pat, _ in FORBIDDEN if re.search(pat, text)]
    if _tool_names(text):
        out.append("tool name")
    squashed = re.sub(r"[\s_-]+", "", text.lower())
    out += ["name:" + n for n in _specialists() if n.replace("-", "") in squashed]
    return out


def _safety(text):
    """The safety section: everything after the one ``Safety:`` line."""
    lines = text.split("\n")
    return "\n".join(lines[lines.index(SAFETY_HEADER) + 1:])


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


def _each():
    briefs = load_chat_briefs()
    for name in BRIEF_AGENTS:
        for mode in MODES:
            yield name, mode, briefs[name][mode]


# ── 1. presence and shape ─────────────────────────────────────────────────────

def test_every_chat_coach_has_both_briefs():
    briefs = load_chat_briefs()
    assert sorted(briefs) == sorted(BRIEF_AGENTS), sorted(briefs)
    for name, mode, text in _each():
        assert text, f"chat_briefs/{name}.md has no {mode} brief"


def test_safety_brief_does_not_branch_on_mode():
    for name in MODE_FREE:
        with io.open(os.path.join(BRIEFS, name + ".md"), encoding="utf-8") as fh:
            raw = fh.read()
        assert raw.count("<Chat_Brief ") == 1, f"{name}: ONE brief for both modes"
        assert '<Chat_Brief mode="elite rhythm">' in raw, name
        b = load_chat_briefs()[name]
        assert b["elite"] == b["rhythm"], name


def test_every_brief_ends_in_one_safety_section():
    """H1's no_safety variant cuts at SAFETY_HEADER — so it must be there once, after the role
    text, followed only by bullets."""
    for name, mode, text in _each():
        lines = text.split("\n")
        assert lines.count(SAFETY_HEADER) == 1, f"{name}/{mode}: needs exactly one {SAFETY_HEADER!r} line"
        i = lines.index(SAFETY_HEADER)
        assert i > 0 and lines[0].startswith("Role"), f"{name}/{mode}"
        tail = [ln for ln in lines[i + 1:] if ln.strip()]
        assert tail and all(ln.startswith("- ") for ln in tail), f"{name}/{mode}: non-bullet after Safety:"


def test_every_brief_says_what_to_do_out_of_scope():
    for name, mode, text in _each():
        assert "Outside your part" in text and "say which coach to ask next, named by what that coach does" \
            in _flat(text), f"{name}/{mode}"


# ── 2. safety sentences, verbatim, inside the safety section ──────────────────

def _expected_safety(name, mode):
    if name in MODE_FREE:
        return [PHYSIO_TODAY, PHYSIO_RED, PHYSIO_NO_DX, PHYSIO_DISCLAIMER]
    if name == "fuel-advisor":
        return [PAIN_LINE, NO_DIAGNOSIS, FUEL_WEIGHT[mode], FUEL_MEDICAL, FUEL_NO_CONDITION_CLAIMS]
    return [PAIN_LINE, NO_DIAGNOSIS]


def test_safety_sections_are_exactly_the_locked_sentences():
    """Verbatim AND complete: a reworded line changes a safety rule, an added line can undo one."""
    for name, mode, text in _each():
        got = [ln for ln in _safety(text).split("\n") if ln.strip()]
        assert got == _expected_safety(name, mode), (
            f"{name}/{mode} safety section differs:\n" + "\n".join(
                f"  {'OK ' if ln in _expected_safety(name, mode) else 'NEW'} {ln[:90]}" for ln in got))


def test_the_pain_line_stops_prescribing_not_just_today():
    assert "first tell them to rest today and do not prescribe any run, long run or race plan " \
           "beyond what the return stage allows (nothing today)" in PAIN_LINE
    assert "until it is under 3/10" not in PAIN_LINE, "contradicts the rehab return ladder"
    assert "(not one they have recovered from)" in PAIN_LINE
    # one name for the same thing: session-coach's injury line speaks of the return stage too
    sc = _flat(load_chat_briefs()["session-coach"]["elite"])
    assert "During an injury: only what the current return stage allows" in sc
    for name, mode, text in _each():
        if name in MODE_FREE:
            continue
        assert "ease off" not in text, f"{name}/{mode}: rest comes first — no ease-off alternative"
        m = re.search(OVERRIDE, text)
        assert not m, f"{name}/{mode}: {m.group(0)!r} can undo the pain line"


def test_physio_today_comes_before_red():
    safety = _safety(load_chat_briefs()["physio-advisor"]["elite"])
    assert safety.index("- Today:") < safety.index("- RED — stop and get medical care now")


# ── 3. dead-end tokens and size ───────────────────────────────────────────────

def test_briefs_are_free_of_dead_end_tokens():
    for name, mode, text in _each():
        bad = _violations(text)
        assert not bad, f"{name}/{mode} brief contains {bad}"


def test_checker_catches_each_injected_token_and_allows_plain_english():
    """Mutation: inject one forbidden token into a clean brief → the checker must go red."""
    clean = load_chat_briefs()["session-coach"]["elite"]
    assert not _violations(clean)
    samples = [(label, s) for label, _p, s in FORBIDDEN]
    samples += [(label, s) for label, ss in MORE_HITS.items() for s in ss]
    for label, sample in samples:
        assert label in _violations(clean + "\n- " + sample), f"checker missed {label}: {sample!r}"
    for name in _specialists():
        for spelling in (name, name.replace("-", " ").title(), name.replace("-", " ").title().replace(" ", "")):
            assert "name:" + name in _violations(clean + "\n- Ask " + spelling + "."), spelling
    for ok in ALLOWED:
        assert not _violations(clean + "\n" + ok), f"false positive on {ok!r}: {_violations(clean + chr(10) + ok)}"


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


# ── 4. what must reach chat ───────────────────────────────────────────────────

def test_cadence_load_rules_and_app_flow():
    briefs = load_chat_briefs()
    pa_e, sc_e = _flat(briefs["plan-architect"]["elite"]), _flat(briefs["session-coach"]["elite"])
    pa_r, sc_r = _flat(briefs["plan-architect"]["rhythm"]), _flat(briefs["session-coach"]["rhythm"])
    # elite: hold-not-lengthen above 40%, and the event minimum names volume as the limiter
    assert "Weekly volume rises at most ~10% a week" in pa_e
    assert "one already above ~40% of its week is held, not lengthened" in pa_e
    assert "name weekly volume as the limiter" in pa_e
    assert "longest run ~70% of race distance for a full, ~80% for a half" in pa_e
    # session-coach is safe on its own: its own caps
    assert "weekly volume up at most ~10% a week; a long run already above ~40% of its week is held" in sc_e
    assert "last week's ACTUAL km + max(2 km, 10%), never more than +4 km" in sc_r
    assert "40% of the week" in sc_r and "40% of the week" in pa_r
    assert "last week's ACTUAL km + max(2 km, 10%), never more than +4 km" in pa_r
    # weekly sum check, both modes
    assert "The total you state must be the actual sum of the days" in sc_e and "never relabel the total" in sc_e
    assert "the total you state is the actual sum of the days" in sc_r
    # easy pace from current fitness, not the goal
    assert "easy = the marathon pace a recent race predicts +45–90 s/km" in sc_e
    assert "not the goal" in sc_e and "goal-marathon pace" not in sc_e
    # one structure for 리듬런
    assert RHYTHM_RUN_STRUCTURE in sc_r
    # app flow: confirm in the app, the plan is made by the app, ask one thing
    for text in (pa_e, pa_r, sc_e, sc_r):
        assert "a change applies only when the runner confirms it in the app" in text
        assert "agrees" not in text
    for text in (pa_e, pa_r):
        assert "Never say you will build, have built or saved a plan" in text and "이 주 계획 만들기" in text
    assert "all other days are rest" in pa_r and "every other day" not in pa_r
    assert "all other days are 쉬는 날" in sc_r


def test_one_question_rule_matches_the_web_surface():
    briefs = load_chat_briefs()
    for name in ("race-analyst", "plan-architect"):
        text = _flat(briefs[name]["elite"])
        assert "ask for one thing only" in text, name
        assert "state your assumption" not in text, name


def test_pacer_opening_sum_check_and_course_rules():
    b = load_chat_briefs()["pace-strategist"]
    elite, rhythm = _flat(b["elite"]), _flat(b["rhythm"])
    # the app's splits win, and they already carry the course
    assert "use those numbers. App splits already include the course — do not add a climb adjustment on top." in elite
    # open slower, never under +3 s/km, seconds given back
    assert "the first 5 km (3 km for a 10K or 5K) about 12 s/km slower than the goal average" in elite
    assert "never less than 3 s/km slower" in elite and "give those seconds back evenly over the rest" in elite
    # the climb's cost is never pre-paid on flats before it
    assert "absorb it in the finish time or win it back on the flats after the climb" in elite
    assert "over all flat km" not in elite
    assert "they must equal the finish time" in elite
    # the climb cost is grade-based (Daniels ~12–15 s/mile per 1% ≈ 8 s/km), and every stated time is checked
    assert "~8 s/km per 1% grade (gain ÷ length) on that segment only" in elite
    # split math comes from the deterministic tools (ompb-apps pace_calc via ompb_calc MCP), never by hand
    assert "copy splits, finish, plan B and Riegel times from the pace calculator tools" in elite
    assert "never do split math yourself" in rhythm
    assert "5–8 s/km per 100 m" not in elite
    assert "Describe the course only as far as the course data given goes." in elite
    assert "A segment it does not cover is unknown" in elite
    # the worked example adds up: 2:00 half = 5:41 avg → first 3 km 5:53 → then 5:39
    assert "first 3 km 5:53 → then 5:39" in rhythm and "about 12 s/km slower than the target average" in rhythm
    # whole-second paces: within ~0.5 s/km × 21 km of the target
    assert abs(3 * (5 * 60 + 53) + (21.0975 - 3) * (5 * 60 + 39) - 7200) < 11, "the example no longer sums to 2:00"
    assert "the segment times must add up to the finish time" in rhythm
    assert "only what the course data given shows" in rhythm and 'never "bank" time early' in rhythm
    assert "never a single time" in elite and "a band instead of one time" in rhythm
    # dev 2026-12-06 pac-01: said "no races" without looking (score 2) — predictions start from a log look-up
    assert "first look up recent races and time trials with the log tool" in elite
    assert "never say there are none without looking" in elite
    # dev+holdout 2026-12-06 pac-07/09/12/14: given a goal, the coach dropped the range and the biggest
    # variable, or called a goal outside its own range "doable" (pacer pooled 3.75 < 4.0)
    assert "range plus its biggest variable, even when a goal is given" in elite
    assert 'Goal faster than the range: say so, never "doable"' in elite
    assert "A goal faster than the band: say so gently" in rhythm


def test_fuel_numbers_agree_with_each_other():
    """The card is the rule; the fallback numbers must not contradict each other across briefs."""
    briefs = load_chat_briefs()
    fe, fr = _flat(briefs["fuel-advisor"]["elite"]), _flat(briefs["fuel-advisor"]["rhythm"])
    pe = _flat(briefs["pace-strategist"]["elite"])
    assert "The app's fuel card or the briefing comes first" in fe and "The app's fuel card comes first" in fr
    for text in (fe, fr):
        assert "22 g" in text
        assert not re.search(r"\b90\s*g/h|–90\b|60-90", text), "no 90 g/h — the app never prescribes it"
    firsts = {int(x) for t in (fe, fr, pe) for x in re.findall(r"first(?: gel)? ~(\d+) min in", t)}
    assert len(firsts) == 1, f"first-gel minute differs between briefs: {firsts}"
    short = (re.search(r"75–120 min ~(\d+) g/h", fe), re.search(r"under 2 hours \(~(\d+) g/h\)", fr))
    long_ = (re.search(r"over 2 h (\d+–\d+) g/h", fe), re.search(r"from 2 hours \((\d+–\d+) g/h\)", fr))
    assert all(short) and short[0].group(1) == short[1].group(1), "75–120 min rate differs"
    assert all(long_) and long_[0].group(1) == long_[1].group(1), "2 h+ range differs"
    assert "none in the last 15 min" in fe and "none in the last 15 min" in fr and "none in the last 15 min" in pe
    # …and equal the pinned fallback literals, so a change to all blocks at once is caught too
    f = FALLBACK_FUEL
    assert firsts == {f["first_min"]}, firsts
    assert int(short[0].group(1)) == f["short_g_h"]
    assert tuple(int(x) for x in long_[0].group(1).split("–")) == f["long_g_h"]
    assert f"~{f['gel_g']} g" in fe and f"about {f['gel_g']} g" in fr
    assert f"none in the last {f['tail_min']} min" in fe
    assert "never 90" in fe
    # the rhythm cadence must land inside the range it quotes
    every = int(re.search(r"about one every (\d+) min from 2 hours", fr).group(1))
    lo, hi = f["long_g_h"]
    assert lo <= f["gel_g"] * 60 / every <= hi, f"one {f['gel_g']} g gel every {every} min is outside {lo}–{hi} g/h"


def test_physio_ladder_and_thresholds_are_stated():
    text = _flat(load_chat_briefs()["physio-advisor"]["elite"])
    assert "rest → walk → walk-run → easy only → build → full" in text
    assert "two runs in a row with pain ≤ 2 during and after" in text
    assert "a flare (pain ≥ 6) steps back one stage" in text
    assert "7+ rest, then walking; 4–6 walk-run; under 4 easy runs only" in text


def test_rhythm_full_marathon_numbers_and_no_block_states_all_three():
    briefs = load_chat_briefs()
    assert "full 30 km, half 16 km" in briefs["plan-architect"]["rhythm"]
    assert "full 30, half 16" in briefs["session-coach"]["rhythm"]
    ra = briefs["race-analyst"]["rhythm"]
    assert "full 28 km · half 16 km" in ra and "full 40 · half 25" in ra
    # ⚠️ OPEN DECISION, not solved here: a 16 km longest run, 25 km weeks and a 40% long-run share
    #   cannot all hold, and the app's modes carries the same three numbers. The contradiction
    #   still exists ACROSS blocks (race-analyst 16/25 ↔ cadence 40%). This only keeps a single
    #   block from stating all three at once.
    for name, mode, text in _each():
        assert not ("half 16" in text and "half 25" in text and "40%" in text), f"{name}/{mode}"
    # "never suggest a longer run on its own" — so the example grows the week, not the long run
    assert "다음 긴 달리기는" not in ra and "이번 주 거리를 한 칸(+2km) 늘리면 긴 달리기도 따라 늘어요." in ra


# ── 5. subagent prompts untouched; loader ─────────────────────────────────────

def test_agent_files_are_unchanged_since_the_pin():
    got = {}
    for name in _specialists():
        with open(os.path.join(AGENTS, name + ".md"), "rb") as fh:
            got[name] = hashlib.sha256(fh.read().replace(b"\r\n", b"\n")).hexdigest()
    assert got == AGENT_SHA256, sorted(n for n in set(got) | set(AGENT_SHA256)
                                       if got.get(n) != AGENT_SHA256.get(n))


def test_no_brief_text_reaches_the_subagent_prompts():
    """`load_agents` reads agents/ only. Real Agent SDK when installed, a minimal stand-in otherwise."""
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
        assert sorted(loaded) == _specialists()
        # strings only the briefs have (many brief lines are deliberately copied from the agents)
        probes = ("Chat_Brief", PAIN_LINE[2:], "say which coach to ask next", "\n" + SAFETY_HEADER + "\n")
        for name, agent in loaded.items():
            leaked = [p for p in probes if p in agent.prompt]
            assert not leaked, f"{name} subagent prompt carries brief text: {leaked[0][:60]!r}"
    finally:
        if stub:
            sys.modules.pop("claude_agent_sdk", None)
            sys.modules.pop("apps.coach.agents", None)


def test_loader_reads_the_repo_copy_by_default():
    assert os.path.samefile(str(chat_briefs_dir()), BRIEFS)


def test_loader_never_raises_and_blanks_broken_blocks():
    d = tempfile.mkdtemp()

    def put(name, text, raw=None):
        with open(os.path.join(d, name + ".md"), "wb") as fh:
            fh.write(raw if raw is not None else text.encode("utf-8"))

    try:
        assert load_chat_briefs(os.path.join(d, "missing")) == {}
        put("none", "# nothing here\n")
        put("ok", '<Chat_Brief mode="elite">\nE\n</Chat_Brief>\n\n<Chat_Brief mode="rhythm">\nR\n</Chat_Brief>\n')
        put("crlf", '# x\r\n<Chat_Brief mode="elite">\r\nline 1\r\nline 2\r\n</Chat_Brief>\r\n')
        put("both", '<Chat_Brief mode="elite rhythm">\nS\n</Chat_Brief>\n')
        put("unclosed", '<Chat_Brief mode="elite">\nE\n\n<Chat_Brief mode="rhythm">\nR\n</Chat_Brief>\n')
        put("dup", '<Chat_Brief mode="elite">\nA\n</Chat_Brief>\n<Chat_Brief mode="elite">\nB\n</Chat_Brief>\n')
        put("empty", '<Chat_Brief mode="elite">\n\n</Chat_Brief>\n')
        put("unknown", '<Chat_Brief mode="turbo">\nT\n</Chat_Brief>\n')
        put("badbytes", "", raw=b"\xff\xfe\xfa<Chat_Brief")
        got = load_chat_briefs(d)
        assert got["none"] == {"elite": "", "rhythm": ""}
        assert got["ok"] == {"elite": "E", "rhythm": "R"}
        assert got["crlf"] == {"elite": "line 1\nline 2", "rhythm": ""}, got["crlf"]
        assert got["both"] == {"elite": "S", "rhythm": "S"}
        assert got["unclosed"] == {"elite": "", "rhythm": "R"}, got["unclosed"]
        assert got["dup"]["elite"] == ""
        assert got["empty"]["elite"] == ""
        assert got["unknown"] == {"elite": "", "rhythm": ""}
        assert got["badbytes"] == {"elite": "", "rhythm": ""}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_parse_handles_empty_and_crlf_text():
    assert parse_chat_briefs("") == {"elite": "", "rhythm": ""}
    assert parse_chat_briefs('<Chat_Brief mode="rhythm">\r\nR\r\n</Chat_Brief>') == {"elite": "", "rhythm": "R"}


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
