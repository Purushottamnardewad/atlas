import type { AskState, Attempt } from "../askState";
import { count } from "../format";

// The stages an answer goes through, as far as it has got.
export function Progress({ state }: { state: AskState }) {
  const { routed, retrieved, attempts, running, stopped } = state;
  const steps: { text: string; bad?: boolean }[] = [];

  if (routed) {
    steps.push({
      text:
        routed.mode === "impact"
          ? routed.target
            ? `Read as a dependency question about ${routed.target.qualified_name}`
            : "Read as a dependency question"
          : "Read as a question about how the code works",
    });
  }
  if (retrieved) {
    const found = [`Found ${count(retrieved.excerpts.length, "piece")} of code to read`];
    if (retrieved.similarity !== null) found.push(`closest match ${retrieved.similarity.toFixed(2)}`);
    if (retrieved.dependents) found.push(`${count(retrieved.dependents, "dependent")} in the graph`);
    steps.push({ text: found.join(", ") });
  }
  for (const attempt of attempts) {
    const again = attempt.attempt > 1 ? " again" : "";
    steps.push({ text: `${attempt.model ?? "The model"} is writing${again}` });
    if (attempt.checked) steps.push(verdict(attempt));
    if (attempt.fetched) {
      // the end of the qualified name is enough here
      const names = attempt.fetched.map((name) => name.split(".").slice(-2).join("."));
      steps.push({ text: `Went back for code it said was missing: ${names.join(", ")}` });
    }
  }

  if (!steps.length && !running && !stopped) return null;
  return (
    <ol className="progress" aria-label="Progress">
      {steps.map((step, i) => {
        const last = i === steps.length - 1;
        const current = running && last;
        // the stage a stop cut short never finished, so it gets no tick
        const cut = stopped && last && !step.bad;
        return (
          <li key={i} className={step.bad ? "bad" : current ? "current" : cut ? "cut" : "done"}>
            {step.text}
            {current && "…"}
          </li>
        );
      })}
      {running && !steps.length && <li className="current">Starting…</li>}
      {stopped && <li className="cut">Stopped. The call already in progress is still billed. No more will be made.</li>}
    </ol>
  );
}

function verdict({ checked }: Attempt): { text: string; bad?: boolean } {
  if (!checked) return { text: "" };
  const size = `${count(checked.statements, "statement")}, ${count(checked.citations, "citation")}`;
  if (checked.passed) return { text: `Checked ${size}: every citation holds` };
  const wrong = [];
  if (checked.failed_citations)
    wrong.push(`${count(checked.failed_citations, "citation")} did not hold`);
  if (checked.flagged_statements)
    wrong.push(
      `${count(checked.flagged_statements, "statement")} named something the cited lines do not show`,
    );
  // an empty draft fails too, with nothing in particular to point at
  return { text: `Checked ${size}: ${wrong.join(", ") || "not usable"}`, bad: true };
}
