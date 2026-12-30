import { describe, expect, it } from "vitest";
import { parseClientError } from "./client-error";

describe("parseClientError", () => {
  it("keeps the known fields and cuts them to size", () => {
    const parsed = parseClientError(JSON.stringify({ message: "x".repeat(900), path: "/chat", digest: 7, extra: "no" }));
    expect(parsed).toEqual({ message: "x".repeat(300), stack: "", digest: "", path: "/chat" });
  });

  it("keeps a message on one line, so it cannot forge a second log entry", () => {
    expect(parseClientError(JSON.stringify({ message: "a\nERROR b" }))?.message).toBe("a ERROR b");
  });

  it.each(["", "[]", "null", "{}", '{"message":3}', "not json", JSON.stringify({ message: "x".repeat(7000) })])(
    "refuses %.20s",
    (body) => expect(parseClientError(body)).toBeNull(),
  );
});
