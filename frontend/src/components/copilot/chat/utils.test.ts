import { describe, expect, it } from "vitest";
import type { Turn } from "@/types";
import { canEditUserTurn, composeAllTurns, turnImageAttachments } from "./utils";

const userTurn: Turn = {
  type: "user",
  content: [{ type: "text", text: "你是谁?" }],
  uuid: "u-1",
};

const assistantDraft: Turn = {
  type: "assistant",
  content: [{ type: "text", text: "我是 ArcReel..." }],
  uuid: "draft-1",
};

const interruptTurn: Turn = {
  type: "system",
  content: [{ type: "interrupt_notice" }],
  uuid: "sys-1",
};

const taskProgressSysTurn: Turn = {
  type: "system",
  content: [{ type: "task_progress", task_id: "t1", status: "task_started" }],
  uuid: "sys-2",
};

describe("composeAllTurns", () => {

  it("inserts draft before interrupt_notice when last turn is interrupt_notice", () => {
    expect(
      composeAllTurns([userTurn, interruptTurn], assistantDraft),
    ).toEqual([userTurn, assistantDraft, interruptTurn]);
  });

  it("does not reorder for non-interrupt system turns", () => {
    expect(
      composeAllTurns([userTurn, taskProgressSysTurn], assistantDraft),
    ).toEqual([userTurn, taskProgressSysTurn, assistantDraft]);
  });
});

describe("turnImageAttachments", () => {
  it("takes image blocks back to the transport shape, in block order", () => {
    const turn: Turn = {
      type: "user",
      uuid: "u-10",
      content: [
        { type: "image", source: { type: "base64", media_type: "image/png", data: "AAAA" } },
        { type: "text", text: "按图改" },
        { type: "image", source: { type: "base64", media_type: "image/jpeg", data: "BBBB" } },
      ],
    };
    expect(turnImageAttachments(turn)).toEqual([
      { data: "AAAA", media_type: "image/png" },
      { data: "BBBB", media_type: "image/jpeg" },
    ]);
  });

  it("drops image blocks that carry no base64 payload", () => {
    const turn: Turn = {
      type: "user",
      uuid: "u-11",
      content: [
        { type: "image" },
        { type: "image", source: { type: "base64", media_type: "image/png", data: "AAAA" } },
      ],
    };
    expect(turnImageAttachments(turn)).toEqual([{ data: "AAAA", media_type: "image/png" }]);
  });
});

describe("canEditUserTurn", () => {
  const idle = { sessionStatus: null, hasPendingQuestion: false, isSending: false, hasQueuedMessages: false } as const;

  it("rejects a turn without uuid — there is no anchor to rewrite from", () => {
    expect(canEditUserTurn({ ...userTurn, uuid: undefined }, idle)).toBe(false);
  });

  it("rejects question answers — they are questionnaire receipts, not user messages", () => {
    const answerTurn: Turn = {
      type: "user",
      uuid: "u-2",
      content: [{ type: "question_answer", answers: { "格式？": "摘要" }, text: "摘要" }],
    };
    expect(canEditUserTurn(answerTurn, idle)).toBe(false);
  });

  it("allows a user turn with an image attachment and no plain text", () => {
    const imageOnly: Turn = {
      type: "user",
      uuid: "u-3",
      content: [{ type: "image", source: { type: "base64", media_type: "image/png", data: "x" } }],
    };
    expect(canEditUserTurn(imageOnly, idle)).toBe(true);
  });
});
