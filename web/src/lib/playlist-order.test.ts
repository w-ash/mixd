import { describe, expect, it } from "vitest";

import {
  applyOrder,
  type MoveTarget,
  moveEntries,
  putBack,
} from "./playlist-order";

const list = (letters: string) => [...letters];

function move(order: string, ids: string, target: MoveTarget) {
  return moveEntries(list(order), list(ids), target).join("");
}

function undo(now: string, before: string, ids: string) {
  return putBack(list(now), list(before), list(ids)).join("");
}

describe("moveEntries", () => {
  it.each<[string, string, string, MoveTarget, string]>([
    ["one entry to the top", "abcde", "c", "top", "cabde"],
    ["one entry to the bottom", "abcde", "c", "bottom", "abdec"],
    ["one entry up", "abcde", "c", "up", "acbde"],
    ["one entry down", "abcde", "c", "down", "abdce"],
    ["one entry to a position", "abcde", "a", { position: 4 }, "bcdae"],
    ["one entry back to a position", "abcde", "e", { position: 2 }, "aebcd"],
    ["past the end, to the end", "abcde", "a", { position: 99 }, "bcdea"],
    ["a block in its own order", "abcde", "db", "top", "bdace"],
    ["a block to a position", "abcde", "ab", { position: 3 }, "cdabe"],
    ["a scattered block up, together", "abcde", "ce", "up", "acebd"],
    ["a scattered block down, together", "abcde", "ac", "down", "bdace"],
  ])("moves %s", (_name, order, ids, target, expected) => {
    expect(move(order, ids, target)).toBe(expected);
  });

  it.each<[string, string, string, string, string]>([
    ["down onto an entry lands after it", "abcde", "b", "d", "acdbe"],
    ["up onto an entry lands before it", "abcde", "d", "b", "adbce"],
    ["a block down lands after it", "abcde", "ab", "d", "cdabe"],
    ["a block up lands before it", "abcde", "be", "a", "beacd"],
  ])("drops %s", (_name, order, ids, onto, expected) => {
    const from = ids[0];
    expect(move(order, ids, { from, onto })).toBe(expected);
  });

  it("drops a block on one of its own entries", () => {
    // `a` is dragged down onto `d`, which travels with it.
    expect(move("abcde", "ad", { from: "a", onto: "d" })).toBe("bcade");
  });

  it.each<[string, string, MoveTarget]>([
    ["the first entry up", "a", "up"],
    ["the first entry to the top", "a", "top"],
    ["the last entry down", "e", "down"],
    ["an entry to where it is", "c", { position: 3 }],
    ["an entry that is not in the list", "z", "top"],
    ["the whole list", "abcde", "bottom"],
  ])("returns the same list for %s", (_name, ids, target) => {
    const order = list("abcde");
    expect(moveEntries(order, list(ids), target)).toBe(order);
  });
});

describe("putBack", () => {
  it("reverses every move of every block", () => {
    const before = list("abcde");
    const blocks = Array.from({ length: 31 }, (_, bits) =>
      before.filter((_id, i) => (bits + 1) & (1 << i)),
    );
    const targets: MoveTarget[] = [
      "top",
      "bottom",
      "up",
      "down",
      ...before.map((_id, i) => ({ position: i + 1 })),
    ];
    for (const block of blocks) {
      for (const target of targets) {
        const moved = moveEntries(before, block, target);
        expect(putBack(moved, before, block)).toEqual(before);
      }
    }
  });

  it("keeps an entry added since the move", () => {
    expect(undo("xbcyaz", "abc", "a")).toBe("xabcyz");
  });

  it("keeps another move made since", () => {
    // `a` went to the bottom, then `d` to the top.
    expect(undo("dbcea", "abcde", "a")).toBe("dabce");
  });

  it("goes below when the neighbour above is gone", () => {
    expect(undo("adec", "abcde", "c")).toBe("acde");
  });

  it("looks further when both neighbours are gone", () => {
    expect(undo("aec", "abcde", "c")).toBe("ace");
  });

  it("returns each entry of a scattered block to its own place", () => {
    expect(undo("bdxace", "abcde", "bd")).toBe("xabcde");
  });

  it("leaves out an entry removed since the move", () => {
    expect(undo("cda", "abcd", "ab")).toBe("acd");
  });

  it("returns the same list when everything is in place", () => {
    const order = list("abc");
    expect(putBack(order, list("abc"), ["b"])).toBe(order);
  });
});

describe("applyOrder", () => {
  it.each([
    ["puts the saved entries in the wanted order", "abc", "cab", "cab"],
    ["leaves out what was removed since", "ac", "cab", "ca"],
    ["keeps an added entry beside its neighbour", "abxc", "cab", "cabx"],
  ])("%s", (_name, saved, wanted, expected) => {
    expect(applyOrder(list(saved), list(wanted)).join("")).toBe(expected);
  });

  it("returns the saved list when it is in the wanted order", () => {
    const saved = list("abc");
    expect(applyOrder(saved, list("abzc"))).toBe(saved);
  });
});
