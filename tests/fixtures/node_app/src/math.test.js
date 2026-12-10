import { describe, it, expect } from "vitest";
import { add, multiply } from "./math.js";

describe("math", () => {
  it("adds", () => {
    expect(add(2, 3)).toBe(5);
  });

  it("multiplies", () => {
    expect(multiply(2, 3)).toBe(6);
  });
});
