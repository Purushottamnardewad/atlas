"""The one place that talks to the Claude API.

Everything else sees a Generator: something that takes a system prompt and a
message and hands back a Draft. Tests use a fake one.
"""

from dataclasses import dataclass
from typing import Protocol

import anthropic
from pydantic import BaseModel, ValidationError

from atlas.answer.model import Draft, Usage

# dollars per million tokens (input, output), list prices in November 2026.
# only used to print what a run cost
PRICES = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


# the most a call may write, thinking included. well above the size of an answer
MAX_TOKENS = 8000


class GeneratorError(Exception):
    pass


@dataclass(slots=True)
class Generation:
    # None when the model refused or what came back was not a usable draft
    draft: Draft | None
    stop_reason: str | None
    usage: Usage


class Generator(Protocol):
    name: str

    def generate(self, system: str, message: str) -> Generation: ...


def cost(model: str | None, usage: Usage) -> float | None:
    if model not in PRICES:
        return None
    per_input, per_output = PRICES[model]
    return (usage.input_tokens * per_input + usage.output_tokens * per_output) / 1_000_000


class ClaudeGenerator:
    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        effort: str | None = None,
        max_tokens: int = MAX_TOKENS,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        self.name = model
        self._effort = effort
        self._max_tokens = max_tokens
        hint = "Put ANTHROPIC_API_KEY in the environment or in .env."
        try:
            self._client = client or anthropic.Anthropic(api_key=api_key, max_retries=4)
        except anthropic.AnthropicError as exc:
            raise GeneratorError(f"could not set up the Claude client: {exc} {hint}") from exc
        # the SDK only notices a missing key when the first request is made
        if not (self._client.api_key or self._client.auth_token or self._client.credentials):
            raise GeneratorError(f"no Claude API key. {hint}")
        self._formats: dict[type[BaseModel], dict] = {}

    def generate(self, system: str, message: str) -> Generation:
        draft, stop_reason, usage = self.complete(system, message, Draft)
        return Generation(draft, stop_reason, usage)

    def complete[T: BaseModel](
        self, system: str, message: str, shape: type[T]
    ) -> tuple[T | None, str | None, Usage]:
        """One request whose reply has to be JSON of the given shape.

        Returns None for the reply when the model refused or the JSON was cut
        off, along with why it stopped.
        """
        if shape not in self._formats:
            # the schema makes the API return JSON of exactly this shape
            schema = anthropic.transform_schema(shape)
            self._formats[shape] = {"type": "json_schema", "schema": schema}
        output_config: dict = {"format": self._formats[shape]}
        if self._effort:
            output_config["effort"] = self._effort
        try:
            response = self._client.messages.create(
                model=self.name,
                max_tokens=self._max_tokens,
                system=system,
                messages=[{"role": "user", "content": message}],
                output_config=output_config,
            )
        except anthropic.AuthenticationError as exc:
            raise GeneratorError(
                "the Claude API rejected the key. Check ANTHROPIC_API_KEY in the"
                " environment or in .env."
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise GeneratorError("could not reach the Claude API") from exc
        except anthropic.APIStatusError as exc:
            problem = f"the Claude API returned {exc.status_code}: {exc.message}"
            raise GeneratorError(problem) from exc

        usage = Usage(1, response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal":
            return None, "refusal", usage
        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            parsed = shape.model_validate_json(text)
        except ValidationError:
            # cut off by max_tokens, most likely. there is nothing to salvage
            # from half a JSON object
            parsed = None
        return parsed, response.stop_reason, usage
