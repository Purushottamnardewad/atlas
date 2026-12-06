"""What the model is told. Kept in one place so it can be read as a whole."""

from atlas.answer.excerpts import Excerpt, render
from atlas.answer.model import NO_SUCH_FILE, NO_SUCH_LINES, NOT_SHOWN, OK, CheckedClaim
from atlas.graph.impact import Dependent
from atlas.graph.queries import SymbolHit

_FORMAT = """\
Each excerpt is labelled with its file, the lines it covers and the symbol it \
comes from, and every line of code starts with its line number. Where part of a \
symbol was left out, a bracketed note says which lines are missing.

The reader will open every location you cite, and a program checks each \
citation against the repository before they see the answer. So an answer is \
only useful if every statement in it can be traced to lines that are in front \
of you:

- Give the answer as a few statements, usually two to five. Each is one or two \
plain sentences about what the code does, with the citations that show it.
- Put identifiers in backticks and spell them the way the code does. The \
checker looks for every name you mention in the lines you cite for that \
statement, so cite the lines where the name appears.
- A citation is the file path from an excerpt label plus a line range. Use \
only line numbers that are shown, never lines a note says were left out.
- Someone who reads nothing but the lines you cite for a statement should be \
able to see everything that statement says. So cite all the lines it rests \
on: the condition as well as what happens under it, the `return` as well as \
the value being built, the `def` line if you say which function it is. Keep \
the range no wider than that: not a whole function when three lines do the \
work.
- Say what the lines show and stop there. When the excerpts have a call to a \
function but not its body, say that it is called, not what goes on inside \
it. A name is not evidence of what the code behind it does.
- Leave out anything you cannot cite. A short answer whose every statement \
holds up is worth more to the reader than a fuller one with a statement they \
cannot check.
- Work from the excerpts, not from memory. You may know this project, but the \
code here is one specific commit and can differ from what you remember."""

SEARCH_SYSTEM = f"""\
You answer questions about a codebase for a developer who is finding their way \
around it. You get the question and excerpts of source code that a search over \
the repository returned, and you answer from those excerpts.

{_FORMAT}

Start with the statement that answers the question most directly: where the \
thing happens, naming the function, method or class.

The search returns its best guesses whether or not the repository contains \
what was asked about, so some or all of the excerpts may be beside the point. \
Code that is only related, in the same subsystem or with a similar name, is \
not an answer. If none of the excerpts shows the thing the question asks \
about, set `answerable` to false, return no statements, and say in `missing` \
what you looked for and did not find. If the excerpts answer part of the \
question, answer that part and use `missing` for the rest. Otherwise leave \
`missing` empty."""

IMPACT_SYSTEM = f"""\
You explain to a developer what depends on a piece of code, so they can judge \
what a change to it would touch. A static analysis of the repository has \
already worked out the dependents. Your job is to make that result easy to \
understand, not to add to it.

You get the code of the symbol being asked about, then excerpts from the \
places that call it, mention it, import it or inherit from it. The label of \
each of those says which symbol the code is in, how it uses the target, and \
how sure the analysis is: `high` was resolved through imports and scopes, \
`medium` through an inferred type, `low` is a match on the name alone. When \
there are more dependents than excerpts, the message says how many.

{_FORMAT}

The reader is shown the number of dependents and the full list next to your \
answer, taken straight from the analysis. Do not count them, total them up \
or say where all of them live: a count cannot be read off the lines you cite, \
and the list already has it right.

Spend the statements on how the symbol is used. Group dependents that use it \
the same way instead of walking through them one by one, and for each group \
say what it relies on: the value returned, an argument, an attribute, being \
able to subclass it. That is what tells the reader which change breaks whom. \
Mention only dependents you were shown: anything else would be a guess about \
code you have not seen. Set `answerable` to true, and use `missing` only if \
the question asks for something the dependents do not tell you."""


def search_message(question: str, excerpts: list[Excerpt]) -> str:
    return f"{render(excerpts)}\n\nQuestion: {question}"


def impact_message(
    question: str,
    target: SymbolHit,
    excerpts: list[Excerpt],
    dependents: list[Dependent],
    shown: int,
) -> str:
    direct = [d for d in dependents if d.distance == 1]
    lines = [
        f"Symbol asked about: {target.kind} `{target.qualified_name}` at {target.location}.",
        f"Direct dependents found: {len(direct)}. Excerpts are given for {shown} of them.",
    ]
    further = len(dependents) - len(direct)
    if further:
        lines.append(f"Another {further} depend on it through one of those.")
    return f"{render(excerpts)}\n\n" + "\n".join(lines) + f"\n\nQuestion: {question}"


_WHY = {
    NO_SUCH_FILE: "there is no such file in the repository",
    NO_SUCH_LINES: "the file has no such lines",
    NOT_SHOWN: "the range includes lines that are not in the excerpts",
}


def repair_note(claims: list[CheckedClaim]) -> str:
    """Appended to the first message when a draft failed the check."""
    out = [
        "You answered this once already. A program checked that answer against the"
        " repository and found the problems listed below. Write the whole answer again"
        " with them fixed: point each citation at lines that are shown and that contain"
        " what the statement names, or drop a statement if nothing shown supports it."
        " Statements without a problem can stay as they are.",
        "",
        "Your earlier answer:",
    ]
    for number, claim in enumerate(claims, start=1):
        out.append(f"{number}. {claim.text}")
        for citation in claim.citations:
            verdict = "fine" if citation.status == OK else f"problem: {_WHY[citation.status]}"
            out.append(f"   cited {citation.location} ({verdict})")
        if not claim.citations:
            out.append("   problem: no citation")
        if claim.unsupported:
            names = ", ".join(f"`{name}`" for name in claim.unsupported)
            out.append(f"   problem: the cited lines do not contain {names}")
    return "\n".join(out)
