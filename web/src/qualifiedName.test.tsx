import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { QualifiedName } from "./components/QualifiedName";

afterEach(cleanup);

test("a dotted name reads the same and may wrap after each dot", () => {
  const { container } = render(<QualifiedName name="django.contrib.auth.views" />);
  const code = container.querySelector("code")!;
  expect(code.textContent).toBe("django.contrib.auth.views");
  expect(code.querySelectorAll("wbr")).toHaveLength(3);
  expect(code.innerHTML).toBe("django.<wbr>contrib.<wbr>auth.<wbr>views");
});

test("a name without dots has nowhere to wrap", () => {
  const { container } = render(<QualifiedName name="main" />);
  expect(container.querySelector("code")!.innerHTML).toBe("main");
});
