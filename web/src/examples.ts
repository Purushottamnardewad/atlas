// The example questions under the Ask box.

// questions known to find good code in the repos the demo ships with
const EXAMPLES: Record<string, string[]> = {
  django: [
    "Where is the session cookie set?",
    "How does the ORM decide between INSERT and UPDATE on save?",
    "What depends on get_user_model?",
  ],
  hono: [
    "How does the router pick a handler for a request?",
    "Where are cookies parsed and set?",
    "What depends on HTTPException?",
  ],
  httpx: [
    "How does the client follow redirects?",
    "Where are timeouts applied to a request?",
    "What depends on Timeout?",
  ],
};

// for any other repo. these make sense in most codebases
const GENERAL = ["Where does the program start?", "How are errors handled?", "How is configuration loaded?"];

export function examplesFor(repo: string): string[] {
  return EXAMPLES[repo] ?? GENERAL;
}
