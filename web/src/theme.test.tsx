import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import { ThemeSwitch } from "./components/ThemeSwitch";

afterEach(() => {
  cleanup();
  localStorage.clear();
  delete document.documentElement.dataset.theme;
});

test("the switch flips between light and dark and remembers the pick", async () => {
  const user = userEvent.setup();
  render(<ThemeSwitch />);
  const toggle = screen.getByRole("switch", { name: "Dark mode" });

  // nothing picked and no system setting to read: light
  expect(toggle.getAttribute("aria-checked")).toBe("false");

  await user.click(toggle);
  expect(toggle.getAttribute("aria-checked")).toBe("true");
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(localStorage.getItem("atlas.theme")).toBe("dark");

  await user.click(toggle);
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(localStorage.getItem("atlas.theme")).toBe("light");
});

test("a pick made on an earlier visit is shown", () => {
  localStorage.setItem("atlas.theme", "dark");
  render(<ThemeSwitch />);
  expect(screen.getByRole("switch", { name: "Dark mode" }).getAttribute("aria-checked")).toBe("true");
});
