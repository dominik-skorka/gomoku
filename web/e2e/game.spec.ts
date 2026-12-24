import { readFile } from "node:fs/promises";
import { devices, expect, type Page, test } from "@playwright/test";

// The shipped config.json also names a Rust server.  Unless a test answers for
// it, it is down: no test may reach one that happens to run on this machine.
test.beforeEach(({ page }) => page.route("**/api-rust/**", (route) => route.fulfill({ status: 502, body: "{}" })));

/** Engine stub: answers each move request with the next cell of `cells`. */
async function stubEngine(page: Page, cells: [number, number][]) {
  const requests: unknown[] = [];
  let i = 0;
  await page.route("**/api/v1/move", async (route) => {
    requests.push(route.request().postDataJSON());
    const [row, col] = cells[i++ % cells.length] as [number, number];
    await route.fulfill({ json: { move: { row, col, position: "" }, brain: "stub", diagnostics: null } });
  });
  return requests;
}

async function startGame(page: Page, black: "Human" | "Computer", white: "Human" | "Computer") {
  await page.goto("/");
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("group", { name: /Black/ }).getByText(black, { exact: true }).click();
  await dialog.getByRole("group", { name: /White/ }).getByText(white, { exact: true }).click();
  await dialog.getByRole("button", { name: "Start" }).click();
  await expect(dialog).toBeHidden();
}

/** The list of levels of one colour in the New game dialog. */
const levelList = (page: Page, colour: "Black" | "White") =>
  page.getByRole("dialog").getByRole("group", { name: colour }).getByLabel("Difficulty");

/** Start a game with the saved (default) settings: New game, then Start. */
async function startDefault(page: Page) {
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "Start" }).click();
}

/** Click the intersection at (row, col) of a 15×15 board. */
async function tap(page: Page, row: number, col: number) {
  const board = page.getByRole("application");
  const box = await board.boundingBox();
  if (!box) throw new Error("board not visible");
  const span = 16; // 15 points + 2 × 0.5 margin cells
  const x = box.x + ((1 + col) / span) * box.width;
  const y = box.y + ((1 + row) / span) * box.height;
  const isTouch = await page.evaluate(() => matchMedia("(pointer: coarse)").matches);
  if (isTouch) await page.touchscreen.tap(x, y);
  else await page.mouse.click(x, y);
}

/** The moves in the move list (the visible one on this layout). */
const moveItems = (page: Page) =>
  page.getByRole("list", { name: "Moves" }).filter({ visible: true }).getByRole("listitem");

/** The game status line for screen readers (the player bars show it visually). */
const status = (page: Page) => page.getByTestId("game-status");
const bar = (page: Page, colour: "black" | "white") => page.getByTestId(`player-${colour}`);

test("human vs engine: five in a row wins and turns blue", async ({ page }) => {
  await stubEngine(page, [
    [0, 0],
    [0, 1],
    [0, 2],
    [0, 3],
  ]);
  await startGame(page, "Human", "Computer");
  for (let i = 0; i < 5; i++) {
    // Wait for the engine's reply in the move list, not for the status
    // text: while the status animates out, the previous "Your move" is
    // still on screen, and a tap during the engine's turn is ignored.
    await expect(moveItems(page)).toHaveCount(2 * i);
    await tap(page, 7, 3 + i);
  }
  await expect(moveItems(page)).toHaveCount(9);
  await expect(status(page)).toHaveText(/You won!/);
  await expect(bar(page, "black")).toContainText("Wins");
  await expect(bar(page, "white")).not.toContainText("Wins");
  await expect(page.getByTestId("winning-stone")).toHaveCount(5);
});

test("human vs human: colours alternate on one device and undo takes back one move", async ({ page }) => {
  const requests = await stubEngine(page, [[0, 0]]);
  await startGame(page, "Human", "Human");
  await expect(status(page)).toHaveText(/Black to move/);
  await tap(page, 7, 7);
  await expect(status(page)).toHaveText(/White to move/);
  await tap(page, 6, 6);
  await expect(moveItems(page)).toHaveCount(2);
  await page.getByRole("button", { name: "Undo" }).filter({ visible: true }).click();
  await expect(moveItems(page)).toHaveCount(1);
  await expect(status(page)).toHaveText(/White to move/);
  expect(requests).toHaveLength(0); // no engine involved
});

test("engine vs engine: plays itself, pauses, steps one move at a time", async ({ page }) => {
  const cells: [number, number][] = Array.from({ length: 40 }, (_, k) => [Math.floor(k / 8) * 2, k % 8]);
  const requests = await stubEngine(page, cells);
  await startGame(page, "Computer", "Computer");
  await page.getByText("Fast", { exact: true }).filter({ visible: true }).click();
  await expect.poll(() => requests.length).toBeGreaterThan(3);

  await page.getByRole("button", { name: "Pause" }).filter({ visible: true }).click();
  await expect(status(page)).toHaveText(/Paused/);
  await expect(
    page.getByTestId("player-black").or(page.getByTestId("player-white")).filter({ hasText: "Paused" }),
  ).toHaveCount(1);
  const before = requests.length;
  await page.waitForTimeout(500);
  expect(requests.length).toBe(before);

  await page.getByRole("button", { name: "Step" }).filter({ visible: true }).click();
  await expect.poll(() => requests.length).toBe(before + 1);
  await expect(status(page)).toHaveText(/Paused/);
  expect(await page.getByRole("button", { name: "Undo" }).count()).toBe(0);

  await page.getByRole("button", { name: "Resume" }).filter({ visible: true }).click();
  await expect.poll(() => requests.length).toBeGreaterThan(before + 2);
  // Each request is for the side to move, alternating colours.
  const sides = (requests as { side_to_move: number }[]).slice(0, 4).map((r) => r.side_to_move);
  expect(sides).toEqual([1, 2, 1, 2]);
});

test("rate limited: says so, counts down and retries by itself", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/v1/move", async (route) => {
    calls++;
    if (calls === 1) {
      await route.fulfill({
        status: 429,
        headers: { "Retry-After": "2" },
        json: { detail: { error: "rate_limit_exceeded" } },
      });
    } else {
      await route.fulfill({ json: { move: { row: 0, col: 0, position: "A1" }, brain: "stub", diagnostics: null } });
    }
  });
  await startGame(page, "Computer", "Human");
  // The error shows in the bar of the engine whose move failed (Black).
  await expect(bar(page, "black").getByText("Too many requests.")).toBeVisible();
  await expect(bar(page, "black").getByText(/Retrying in \d s/)).toBeVisible();
  await expect(status(page)).toHaveText(/Your move/, { timeout: 5000 });
  expect(calls).toBe(2);
});

test("resign: asks first, then the computer wins and the game is over", async ({ page }) => {
  await stubEngine(page, [
    [0, 0],
    [0, 1],
  ]);
  await startGame(page, "Human", "Computer");
  await tap(page, 7, 7);
  await expect(status(page)).toHaveText(/Your move/);

  const resign = page.getByRole("button", { name: "Resign" }).filter({ visible: true });
  await resign.click();
  const dialog = page.getByRole("dialog", { name: "Resign the game?" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Keep playing" }).click();
  await expect(dialog).toBeHidden();
  await expect(status(page)).toHaveText(/Your move/);

  await resign.click();
  await dialog.getByRole("button", { name: "Resign" }).click();
  await expect(status(page)).toHaveText("You resigned — the computer wins");
  await expect(bar(page, "white")).toContainText("Wins");
  await expect(bar(page, "black")).toContainText("Resigned");
  await expect(resign).toBeDisabled();
  await expect(page.getByRole("button", { name: "Undo" }).filter({ visible: true })).toBeDisabled();
});

test("move navigation: view earlier positions without changing the game", async ({ page }) => {
  await stubEngine(page, [[0, 0]]);
  await startGame(page, "Human", "Human");
  await tap(page, 7, 7);
  await tap(page, 6, 6);
  await tap(page, 5, 5);
  const nav = page.getByRole("toolbar", { name: "Move navigation" });
  await expect(nav).toContainText("Moves: 3");

  await nav.getByRole("button", { name: "Previous move" }).click();
  await expect(nav).toContainText("Viewing 2/3");
  // Undo waits for the latest position (#130), in human vs human too.
  const undo = page.getByRole("button", { name: "Undo" }).filter({ visible: true });
  await expect(undo).toBeDisabled();
  // The board is read-only while viewing.
  await tap(page, 1, 1);
  await expect(nav).toContainText("Viewing 2/3");
  await expect(moveItems(page)).toHaveCount(3);

  // First move: the position after move 1, not the empty board.
  await nav.getByRole("button", { name: "First move" }).click();
  await expect(nav).toContainText("Viewing 1/3");
  await expect(page.getByRole("button", { name: /^1\.\s*H8/ })).toHaveAttribute("aria-current", "step");
  await expect(nav.getByRole("button", { name: "Previous move" })).toBeDisabled();
  await expect(nav.getByRole("button", { name: "First move" })).toBeDisabled();

  // Clicking a move in the list shows the position after it.
  await page.getByRole("button", { name: /^2\.\s*G7/ }).click();
  await expect(nav).toContainText("Viewing 2/3");
  await page.getByRole("button", { name: /^1\.\s*H8/ }).click();
  await expect(nav).toContainText("Viewing 1/3");
  await expect(page.getByRole("button", { name: /^1\.\s*H8/ })).toHaveAttribute("aria-current", "step");

  // Keyboard: End catches up with the game.
  await page.locator("body").press("End");
  await expect(nav).toContainText("Moves: 3");
  await expect(status(page)).toHaveText(/White to move/);
  await expect(undo).toBeEnabled();
});

test("undo: unavailable while viewing an earlier position; after it the board shows the live game (#130)", async ({
  page,
}) => {
  // White wins along row 0; after the undo its reply is the winning move again.
  await stubEngine(page, [
    [0, 0],
    [0, 1],
    [0, 2],
    [0, 3],
    [0, 4],
    [0, 4],
  ]);
  await startGame(page, "Human", "Computer");
  const black: [number, number][] = [
    [7, 3],
    [7, 4],
    [7, 5],
    [9, 9],
    [11, 11],
  ];
  for (const [i, [row, col]] of black.entries()) {
    await expect(moveItems(page)).toHaveCount(2 * i);
    await tap(page, row, col);
  }
  const nav = page.getByRole("toolbar", { name: "Move navigation" });
  await expect(nav).toContainText("Moves: 10");
  await expect(page.getByTestId("winning-stone")).toHaveCount(5);
  const undo = page.getByRole("button", { name: "Undo" }).filter({ visible: true });
  await expect(undo).toBeEnabled();

  // Viewing an earlier position: Undo waits until the latest move is shown.
  await nav.getByRole("button", { name: "Previous move" }).click();
  await expect(nav).toContainText("Viewing 9/10");
  await expect(undo).toBeDisabled();
  await nav.getByRole("button", { name: "Latest move" }).click();
  await expect(nav).toContainText("Moves: 10");
  await expect(undo).toBeEnabled();

  // Undo, play on, and White's winning reply shows at once, with its line.
  await undo.click();
  await expect(moveItems(page)).toHaveCount(8);
  await tap(page, 12, 12);
  await expect(nav).toContainText("Moves: 10");
  await expect(page.getByTestId("winning-stone")).toHaveCount(5);
  await expect(bar(page, "white")).toContainText("Wins");
});

test("move list follows the game and keeps the move on view visible", async ({ page }) => {
  await stubEngine(page, [[0, 0]]);
  await startGame(page, "Human", "Human");
  // 30 moves, no five in a row: every third column, shifted per row.
  for (let k = 0; k < 30; k++) {
    const row = Math.floor(k / 5);
    await tap(page, row, ((k % 5) * 3 + row) % 15);
  }
  const list = page.getByRole("list").filter({ visible: true }).last();
  const atBottom = () => list.evaluate((el) => Math.abs(el.scrollHeight - el.clientHeight - el.scrollTop) < 2);
  await expect.poll(atBottom).toBe(true);

  // Back to the first move: the list scrolls up to show it.
  await page.getByRole("button", { name: "First move" }).filter({ visible: true }).click();
  const first = page.getByRole("button", { name: /^1\.\s*A1/ });
  await expect(first).toHaveAttribute("aria-current", "step");
  await expect(first).toBeInViewport();
  const visibleInList = await first.evaluate((el) => {
    const box = el.closest("ol")?.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return !!box && r.top >= box.top && r.bottom <= box.bottom;
  });
  expect(visibleInList).toBe(true);

  // Catch up: back to the bottom.
  await page.getByRole("button", { name: "Latest move" }).filter({ visible: true }).click();
  await expect.poll(atBottom).toBe(true);
});

test("touch: one tap places a stone on tablets and phones", async ({ browser }) => {
  for (const device of ["iPad Pro 11", "iPad Pro 11 landscape", "Pixel 7", "iPhone 15"] as const) {
    const context = await browser.newContext({ ...devices[device], locale: "en-US" });
    const page = await context.newPage();
    await stubEngine(page, [[0, 0]]);
    await page.goto("/");
    await startDefault(page);
    const box = await page.getByRole("application").boundingBox();
    if (!box) throw new Error("board not visible");
    await page.touchscreen.tap(box.x + (8 / 16) * box.width, box.y + (8 / 16) * box.height);
    // The move and the engine's reply, both drawn.
    await expect(moveItems(page)).toHaveCount(2);
    await expect(page.getByTestId("stone")).toHaveCount(2);
    await context.close();
  }
});

test("stones are drawn even when the browser runs no animations", async ({ page }) => {
  await stubEngine(page, [[0, 0]]);
  await page.goto("/");
  await startDefault(page);
  // Simulate a browser that never runs (or never finishes) animations.
  await page.addStyleTag({
    content: "*, *::before, *::after { animation: none !important; transition: none !important; }",
  });
  await tap(page, 7, 7);
  const stones = page.getByTestId("stone");
  await expect(stones).toHaveCount(2); // the move and the engine's reply
  for (const stone of await stones.all()) {
    await expect(stone).toBeVisible();
    expect(await stone.evaluate((el) => getComputedStyle(el).opacity)).toBe("1");
  }
});

test("player bars: White above the board, Black below, clocks run on their own turn", async ({ page }) => {
  const requests = await stubEngine(page, [[0, 0]]);
  await startGame(page, "Human", "Human");
  const board = await page.getByRole("application").boundingBox();
  const white = await bar(page, "white").boundingBox();
  const black = await bar(page, "black").boundingBox();
  if (!board || !white || !black) throw new Error("layout not visible");
  expect(white.y + white.height).toBeLessThanOrEqual(board.y);
  expect(black.y).toBeGreaterThanOrEqual(board.y + board.height);

  // Black to move: Black's clock runs, White's stands at 0:00.
  await expect(bar(page, "black")).toHaveAttribute("data-active", "true");
  await expect(bar(page, "black").getByTestId("clock")).toHaveText("0:01", { timeout: 3000 });
  await expect(bar(page, "white").getByTestId("clock")).toHaveText("0:00");
  await tap(page, 7, 7);
  await expect(bar(page, "white")).toHaveAttribute("data-active", "true");
  const blackAfter = await bar(page, "black").getByTestId("clock").textContent();
  await page.waitForTimeout(1200);
  // Black's clock stopped; White's is running.
  await expect(bar(page, "black").getByTestId("clock")).toHaveText(blackAfter ?? "");
  await expect(bar(page, "white").getByTestId("clock")).not.toHaveText("0:00");
  expect(requests).toHaveLength(0);
});

test("loading or reloading the page does not start a game; New game → Start does", async ({ page }) => {
  const requests = await stubEngine(page, [[7, 7]]);
  // Engine plays Black, so a started game would make it move at once.
  await page.goto("/");
  await page.evaluate(() =>
    localStorage.setItem(
      "gomoku.settings",
      JSON.stringify({
        size: 15,
        winLength: 5,
        black: { kind: "engine", preset: "hard" },
        white: { kind: "human", preset: "hard" },
      }),
    ),
  );
  for (const load of [() => page.reload(), () => page.goto("/")]) {
    await load();
    await expect(status(page)).toHaveText("Press New game to start.");
    await page.waitForTimeout(1200);
    expect(requests).toHaveLength(0);
    await expect(bar(page, "black").getByTestId("clock")).toHaveText("0:00");
    await expect(bar(page, "white").getByTestId("clock")).toHaveText("0:00");
    // The board ignores taps before the game starts.
    await tap(page, 3, 3);
    await expect(moveItems(page)).toHaveCount(0);
  }
  await startDefault(page);
  await expect(moveItems(page)).toHaveCount(1);
  expect(requests).toHaveLength(1);
  await expect(status(page)).toHaveText(/Your move/);
});

const BRAINS = {
  brains: [
    {
      name: "negamax",
      settings_schema: { properties: { depth: { type: "integer", minimum: 1, maximum: 10, default: 3 } } },
    },
    {
      name: "alphabeta",
      settings_schema: {
        properties: {
          depth: { type: "integer", minimum: 1, maximum: 10, default: 4 },
          lmr: { type: "boolean", default: false, description: "Late move reductions." },
          evaluator: { $ref: "#/$defs/EvaluatorName", default: "pattern", description: "Static evaluation." },
        },
        $defs: { EvaluatorName: { type: "string" } },
      },
    },
    {
      name: "threat",
      settings_schema: {
        properties: {
          pns_time_s: { type: "number", minimum: 0.1, maximum: 60 },
          threats: { $ref: "#/$defs/Search", description: "Which threats." },
        },
        $defs: {
          Search: { properties: { own: { $ref: "#/$defs/Attack" }, defence: { $ref: "#/$defs/Defence" } } },
          Attack: { properties: { fours: { type: "boolean" }, threes: { type: "boolean" } } },
          Defence: { properties: { block_fours: { type: "boolean" } } },
        },
      },
    },
  ],
};

test("config.json decides the levels and what each sends to the engine", async ({ page }) => {
  await page.route("**/config.json", (route) =>
    route.fulfill({
      json: {
        apiBase: "/api",
        defaultLevel: "blitz",
        levels: [{ id: "blitz", brain: "random", overrides: { seed: 1 }, typicalSeconds: 0 }],
      },
    }),
  );
  const requests = await stubEngine(page, [[0, 0]]);
  await page.goto("/");
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("group", { name: /Black/ }).getByText("Computer", { exact: true }).click();
  // A level without a translation shows its id.
  await expect(levelList(page, "Black").locator("option")).toHaveText(["blitz · < 1 s"]);
  await dialog.getByRole("button", { name: "Start" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ brain: "random", brain_overrides: { seed: 1 } });
});

const SERVER_SETTINGS: Record<string, Record<string, unknown>> = {
  negamax: { depth: 3 },
  alphabeta: { depth: 4, lmr: false, evaluator: "pattern" },
  threat: {
    pns_time_s: 5,
    threats: { own: { fours: true, threes: true }, defence: { block_fours: true } },
  },
};

async function stubBrains(page: Page) {
  await page.route("**/api/v1/brains", (route) => route.fulfill({ json: BRAINS }));
  await page.route("**/api/v1/brains/*/settings", (route) => {
    const name = new URL(route.request().url()).pathname.split("/").at(-2) ?? "";
    return route.fulfill({ json: { name, type: name, settings: SERVER_SETTINGS[name] ?? {} } });
  });
}

test("level settings: show the server's values, mark and send changes, restore them", async ({ page }) => {
  // The shipped levels on one server; for several see below.
  await page.route("**/config.json", async (route) => {
    const { apis: _, ...shipped } = await (await route.fetch()).json();
    await route.fulfill({ json: { ...shipped, apiBase: "/api" } });
  });
  await stubBrains(page);
  const requests = await stubEngine(page, [
    [0, 0],
    [0, 1],
    [0, 2],
  ]);
  await page.goto("/");
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  const dialog = page.getByRole("dialog", { name: "Difficulty levels" });
  await dialog.getByRole("tab", { name: /Easy/ }).click();
  await expect(dialog.getByLabel("Algorithm")).toHaveValue("negamax");
  // config.json sets Easy's depth to 2; the server plays 3: marked as changed.
  await expect(dialog.locator("#param-depth")).toHaveValue("2");
  await expect(dialog.getByTestId("param-depth")).toHaveAttribute("data-changed", "true");
  await expect(dialog.getByTestId("param-depth")).toContainText("Default: 3");

  // Another engine: fields show the server's values, nothing marked.
  await dialog.getByLabel("Algorithm").selectOption("alphabeta");
  await expect(dialog.locator("#param-depth")).toHaveValue("4");
  await expect(dialog.getByTestId("param-depth")).not.toHaveAttribute("data-changed");
  await expect(dialog.locator("#param-lmr")).toHaveValue("false");
  // Descriptions live in an (i) tooltip: hover with a mouse, tap on touch.
  await expect(dialog.getByText("Late move reductions.")).toHaveCount(0);
  const info = dialog.getByRole("button", { name: "lmr: what is this?" });
  const touch = await page.evaluate(() => matchMedia("(pointer: coarse)").matches);
  if (touch) await info.tap();
  else await info.hover();
  await expect(page.getByRole("tooltip")).toHaveText("Late move reductions.");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip")).toHaveCount(0);

  await dialog.locator("#param-depth").fill("3");
  await dialog.locator("#param-lmr").selectOption("true");
  await expect(dialog.getByTestId("param-depth")).toHaveAttribute("data-changed", "true");
  await expect(dialog.getByTestId("param-lmr")).toHaveAttribute("data-changed", "true");
  await expect(dialog.getByRole("tab", { name: /Easy/ })).toContainText("edited here");
  // Typing the server's value again is no change; × goes back to the server's value.
  await dialog.locator("#param-depth").fill("4");
  await expect(dialog.getByTestId("param-depth")).not.toHaveAttribute("data-changed");
  await dialog.locator("#param-depth").fill("3");
  await dialog.getByRole("button", { name: "lmr: Restore the default" }).click();
  await expect(dialog.locator("#param-lmr")).toHaveValue("false");
  await expect(dialog.getByTestId("param-lmr")).not.toHaveAttribute("data-changed");
  await dialog.getByRole("button", { name: "Close" }).click();

  // The change survives a reload (saved in this browser) and is what the engine gets.
  await page.reload();
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const newGame = page.getByRole("dialog");
  await newGame.getByRole("group", { name: /Black/ }).getByText("Computer", { exact: true }).click();
  await levelList(page, "Black").selectOption("easy");
  await newGame.getByRole("group", { name: /White/ }).getByText("Human", { exact: true }).click();
  await newGame.getByRole("button", { name: "Start" }).click();
  await expect.poll(() => requests.length).toBeGreaterThan(0);
  expect(requests.at(-1)).toMatchObject({ brain: "alphabeta", brain_overrides: { depth: 3 } });
  expect((requests.at(-1) as { brain_overrides: object }).brain_overrides).not.toHaveProperty("lmr");

  // Restore all: back to the config's Easy.
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  await dialog.getByRole("button", { name: "Restore all" }).click();
  await dialog.getByRole("tab", { name: /Easy/ }).click();
  await expect(dialog.getByLabel("Algorithm")).toHaveValue("negamax");
  await expect(dialog.locator("#param-depth")).toHaveValue("2");
});

test("level settings: a setting of a named string type is a text field", async ({ page }) => {
  await stubBrains(page);
  const requests = await stubEngine(page, [[0, 0]]);
  await page.goto("/");
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  const dialog = page.getByRole("dialog", { name: "Difficulty levels" });
  await dialog.getByRole("tab", { name: /Hard/ }).click();
  await expect(dialog.locator("#param-evaluator")).toHaveValue("pattern");
  await expect(dialog.getByTestId("group-evaluator")).toHaveCount(0);
  await dialog.locator("#param-evaluator").fill("pattern_open3");
  await expect(dialog.getByTestId("param-evaluator")).toHaveAttribute("data-changed", "true");
  await dialog.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const newGame = page.getByRole("dialog");
  await newGame.getByRole("group", { name: /Black/ }).getByText("Computer", { exact: true }).click();
  await levelList(page, "Black").selectOption("hard");
  await newGame.getByRole("group", { name: /White/ }).getByText("Human", { exact: true }).click();
  await newGame.getByRole("button", { name: "Start" }).click();
  await expect.poll(() => requests.length).toBeGreaterThan(0);
  expect(requests.at(-1)).toMatchObject({ brain: "alphabeta", brain_overrides: { evaluator: "pattern_open3" } });
});

test("level settings: nested groups send the whole group with the change", async ({ page }) => {
  await stubBrains(page);
  const requests = await stubEngine(page, [
    [0, 0],
    [0, 1],
  ]);
  await page.goto("/");
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  const dialog = page.getByRole("dialog", { name: "Difficulty levels" });
  await dialog.getByRole("tab", { name: /Master/ }).click();
  const group = dialog.getByTestId("group-threats");
  await group.locator("summary").click();
  await expect(group.locator("#param-threats-own-fours")).toHaveValue("true");
  await group.locator("#param-threats-own-fours").selectOption("false");
  await expect(group.getByTestId("param-threats-own-fours")).toHaveAttribute("data-changed", "true");
  await dialog.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const newGame = page.getByRole("dialog");
  await newGame.getByRole("group", { name: /Black/ }).getByText("Computer", { exact: true }).click();
  await levelList(page, "Black").selectOption("master");
  await newGame.getByRole("group", { name: /White/ }).getByText("Human", { exact: true }).click();
  await newGame.getByRole("button", { name: "Start" }).click();
  await expect.poll(() => requests.length).toBeGreaterThan(0);
  // The API merges overrides one level deep, so the whole group goes: the
  // server's values with the one change.
  expect(requests.at(-1)).toMatchObject({
    brain: "threat",
    brain_overrides: { threats: { own: { fours: false, threes: true }, defence: { block_fours: true } } },
  });

  // Back to the default: the group is no longer overridden at all.
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  await dialog.getByRole("tab", { name: /Master/ }).click();
  // The dialog keeps the section's open/closed state.
  if (!(await group.evaluate((d) => (d as HTMLDetailsElement).open))) await group.locator("summary").click();
  await group.getByRole("button", { name: "threats.own.fours: Restore the default" }).click();
  await expect(group.getByTestId("param-threats-own-fours")).not.toHaveAttribute("data-changed");
  await expect(dialog.getByRole("tab", { name: /Master/ })).not.toContainText("edited here");
});

test("level settings: the window keeps its size between levels, no tab focused on open", async ({ page }) => {
  await stubBrains(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  const dialog = page.getByRole("dialog", { name: "Difficulty levels" });
  // Opening puts focus inside the dialog, but not on its first tab (Safari drew a focus ring on "Easy").
  await expect
    .poll(() => dialog.evaluate((d) => d.contains(document.activeElement) && document.activeElement !== d))
    .toBe(true);
  for (const tab of await dialog.getByRole("tab").all()) await expect(tab).not.toBeFocused();
  await dialog.getByRole("tab", { name: /Master/ }).click();
  await expect(dialog.locator("#param-pns_time_s")).toBeVisible();
  const master = await dialog.boundingBox();
  await dialog.getByRole("tab", { name: /Easy/ }).click();
  await expect(dialog.locator("#param-depth")).toBeVisible();
  const easy = await dialog.boundingBox();
  expect(easy?.height).toBe(master?.height);
  expect(easy?.width).toBe(master?.width);
});

test("level settings: the scrollbar stays inside the rounded window, between title and footer", async ({ page }) => {
  await stubBrains(page);
  // A short window, so the settings overflow and scroll.
  await page.setViewportSize({ width: page.viewportSize()?.width ?? 400, height: 360 });
  await page.goto("/");
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  const dialog = page.getByRole("dialog", { name: "Difficulty levels" });
  await dialog.getByRole("tab", { name: /Master/ }).click();
  await expect(dialog.locator("#param-pns_time_s")).toBeVisible();
  const close = dialog.getByRole("button", { name: "Close" });
  const layout = await dialog.evaluate(
    (d, closeTop) => {
      const scrollers = [d, ...d.querySelectorAll("*")].filter((e) => {
        const o = getComputedStyle(e).overflowY;
        return (o === "auto" || o === "scroll") && e.scrollHeight > e.clientHeight;
      });
      return {
        // The window itself must not scroll: a scroll container's own scrollbar
        // ignores its border radius and sticks out of the rounded corners.
        windowScrolls: scrollers.includes(d),
        // The window clips its content, scrollbars included, to its rounded outline.
        windowClips: ["hidden", "clip"].includes(getComputedStyle(d).overflowY),
        scrollers: scrollers.length,
        scrollerTop: scrollers[0]?.getBoundingClientRect().top ?? Number.NaN,
        scrollerBottom: scrollers[0]?.getBoundingClientRect().bottom ?? Number.NaN,
        windowTop: d.getBoundingClientRect().top,
        cornerRadius: Number.parseFloat(getComputedStyle(d).borderTopRightRadius),
        closeTop,
      };
    },
    (await close.boundingBox())?.y ?? Number.NaN,
  );
  expect(layout.windowScrolls).toBe(false);
  expect(layout.windowClips).toBe(true);
  expect(layout.scrollers).toBe(1);
  // The scrolling settings end above the footer, so the scrollbar does not run beside it.
  expect(layout.scrollerBottom).toBeLessThanOrEqual(layout.closeTop);
  // They start below the top rounded corner, so the corner does not clip the
  // top of the scrollbar (#174).
  expect(layout.cornerRadius).toBeGreaterThan(0);
  expect(layout.scrollerTop - layout.windowTop).toBeGreaterThanOrEqual(layout.cornerRadius);
  // The keyboard scrolls the settings right after opening, without tabbing into them.
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  await expect(dialog.locator("#param-pns_time_s")).toBeVisible();
  const scrolled = () => dialog.evaluate((d) => Math.max(...[d, ...d.querySelectorAll("*")].map((e) => e.scrollTop)));
  expect(await scrolled()).toBe(0);
  await page.keyboard.press("PageDown");
  await expect.poll(scrolled).toBeGreaterThan(0);
  // The title and the footer stay visible while the settings scroll.
  await dialog.getByRole("button", { name: "Restore this level" }).scrollIntoViewIfNeeded();
  await expect(close).toBeInViewport();
  const title = dialog.getByRole("heading", { name: "Difficulty levels" });
  await expect(title).toBeInViewport({ ratio: 1 });
  // The title sits above the scrolling settings, not inside them.
  const titleBox = await title.boundingBox();
  expect((titleBox?.y ?? Number.NaN) + (titleBox?.height ?? Number.NaN)).toBeLessThanOrEqual(layout.scrollerTop);
});

// --- Several API servers (#243) ---------------------------------------------

/** Python has mcts and plays alphabeta at depth 4; Rust has no mcts and plays it at depth 6. */
async function stubTwoServers(page: Page) {
  await page.route("**/config.json", (route) =>
    route.fulfill({
      json: {
        apis: [
          { id: "python", label: "Python", base: "/api" },
          { id: "rust", label: "Rust", base: "/api-rust" },
        ],
        defaultLevel: "medium",
        levels: [
          { id: "medium", brain: "alphabeta", overrides: { depth: 2 }, typicalSeconds: 0 },
          { id: "hard", brain: "alphabeta", overrides: {}, typicalSeconds: 0 },
        ],
      },
    }),
  );
  await stubBrains(page);
  const python = await stubEngine(page, [
    [0, 0],
    [0, 2],
    [0, 4],
    [0, 6],
  ]);
  const alphabeta = BRAINS.brains.filter((b) => b.name === "alphabeta");
  await page.route("**/api-rust/v1/brains", (route) => route.fulfill({ json: { brains: alphabeta } }));
  await page.route("**/api-rust/v1/brains/*/settings", (route) =>
    route.fulfill({ json: { name: "alphabeta", type: "alphabeta", settings: { depth: 6, lmr: true } } }),
  );
  const rust: unknown[] = [];
  await page.route("**/api-rust/v1/move", async (route) => {
    const move = { row: 2, col: 2 * rust.length, position: "" };
    rust.push(route.request().postDataJSON());
    await route.fulfill({ json: { move, brain: "stub", diagnostics: null } });
  });
  return { python, rust };
}

async function openLevel(page: Page, name: RegExp) {
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  const dialog = page.getByRole("dialog", { name: "Difficulty levels" });
  await dialog.getByRole("tab", { name }).click();
  return dialog;
}

test("several servers: the same engine from each plays in one game", async ({ page }) => {
  const { python, rust } = await stubTwoServers(page);
  await page.goto("/");
  const dialog = await openLevel(page, /Hard/);
  const engine = dialog.getByLabel("Algorithm");
  await expect(engine.locator("optgroup")).toHaveCount(2);
  await expect(engine.locator('optgroup[label="Python"] option')).toHaveText(["negamax", "alphabeta", "threat"]);
  await expect(engine.locator('optgroup[label="Rust"] option')).toHaveText(["alphabeta"]);

  // Each server's own values, although the engine has the same name.
  await expect(engine).toHaveValue("python/alphabeta");
  await expect(dialog.getByTestId("level-server")).toHaveText("Python");
  await expect(dialog.locator("#param-depth")).toHaveValue("4");
  await engine.selectOption("rust/alphabeta");
  await expect(dialog.getByTestId("level-server")).toHaveText("Rust");
  await expect(dialog.locator("#param-depth")).toHaveValue("6");
  await expect(dialog.getByTestId("param-depth")).not.toHaveAttribute("data-changed");
  await expect(dialog.getByRole("tab", { name: /Hard/ })).toContainText("edited here");
  await dialog.locator("#param-depth").fill("5");
  await dialog.getByRole("button", { name: "Close" }).click();
  await page.reload(); // the choice is saved in this browser

  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const newGame = page.getByRole("dialog");
  for (const [colour, level] of [
    ["Black", "medium"],
    ["White", "hard"],
  ] as const) {
    const side = newGame.getByRole("group", { name: colour });
    await side.getByText("Computer", { exact: true }).click();
    await levelList(page, colour).selectOption(level);
  }
  await newGame.getByRole("button", { name: "Start" }).click();
  await expect(bar(page, "black")).toContainText("Computer · Medium · alphabeta (Python)");
  await expect(bar(page, "white")).toContainText("Computer · Hard · alphabeta (Rust)");
  // The page does not grow wider than the screen, and even on a small phone
  // the server stays readable; the name and the engine before it may be cut.
  const viewport = page.viewportSize();
  for (const width of [viewport?.width ?? 0, 320]) {
    await page.setViewportSize({ width, height: viewport?.height ?? 800 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    for (const [colour, server] of [
      ["black", "(Python)"],
      ["white", "(Rust)"],
    ] as const) {
      const label = bar(page, colour).getByText(server);
      // Less than a pixel too narrow already cuts the text, and scrollWidth is rounded.
      const missing = await label.evaluate((e) => {
        const text = document.createRange();
        text.selectNodeContents(e);
        return text.getBoundingClientRect().width - e.getBoundingClientRect().width;
      });
      expect(missing).toBeLessThan(0.01);
    }
  }
  await page.setViewportSize(viewport ?? { width: 1280, height: 720 });

  await expect.poll(() => rust.length).toBeGreaterThan(2);
  await page.getByRole("button", { name: "Pause" }).filter({ visible: true }).click();
  for (const r of python) expect(r).toMatchObject({ side_to_move: 1, brain_overrides: { depth: 2 } });
  for (const r of rust) expect(r).toMatchObject({ side_to_move: 2, brain: "alphabeta", brain_overrides: { depth: 5 } });
});

test("several servers: one that is down does not block the other", async ({ page }) => {
  const { python, rust } = await stubTwoServers(page);
  let down = true;
  await page.route("**/api-rust/**", (route) => (down ? route.fulfill({ status: 502, body: "{}" }) : route.fallback()));
  await page.goto("/");
  const dialog = await openLevel(page, /Hard/);
  const engine = dialog.getByLabel("Algorithm");
  await expect(engine.locator('optgroup[label="Python"] option')).toHaveCount(3);
  // The page asks a few times before it gives up.
  const note = dialog.getByText("Rust: Could not load the algorithms from the server.");
  await expect(note).toBeVisible({ timeout: 15_000 });
  await engine.selectOption("python/negamax");
  await expect(dialog.locator("#param-depth")).toHaveValue("3");
  await dialog.getByRole("button", { name: "Close" }).click();
  await startGame(page, "Computer", "Human"); // reloads the page; Medium plays on Python
  await expect.poll(() => python.length).toBe(1);
  expect(rust).toHaveLength(0);
  // Naming the engine and its server keeps the bar on one line, as high as a human's.
  const height = async (colour: "black" | "white") => (await bar(page, colour).boundingBox())?.height;
  await expect(status(page)).toHaveText(/Your move/);
  expect(await height("black")).toBe(await height("white"));

  // Once it answers, Retry brings its engines.
  await openLevel(page, /Hard/);
  await expect(note).toBeVisible({ timeout: 15_000 });
  down = false;
  await dialog.getByRole("button", { name: "Retry" }).click();
  await expect(engine.locator('optgroup[label="Rust"] option')).toHaveText(["alphabeta"]);
  await expect(note).toHaveCount(0);
});

test("several servers: a level whose server is down stays on it and says so", async ({ page }) => {
  const { python } = await stubTwoServers(page);
  let down = true;
  await page.route("**/api-rust/**", (route) => (down ? route.fulfill({ status: 502, body: "{}" }) : route.fallback()));
  await page.goto("/");
  await page.evaluate(() =>
    localStorage.setItem(
      "gomoku.levels",
      JSON.stringify({ medium: { api: "rust", brain: "alphabeta", overrides: {} } }),
    ),
  );
  await page.reload();
  const dialog = await openLevel(page, /Medium/);
  await expect(dialog.getByLabel("Algorithm")).toHaveValue("rust/alphabeta");
  await expect(dialog.getByText("The parameters cannot be shown until this level's server answers.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();
  await page.evaluate(() =>
    localStorage.setItem(
      "gomoku.settings",
      JSON.stringify({
        size: 15,
        winLength: 5,
        black: { kind: "engine", preset: "medium" },
        white: { kind: "human", preset: "medium" },
      }),
    ),
  );
  await page.reload();
  await startDefault(page);
  await expect(bar(page, "black").getByRole("button", { name: "Retry" })).toBeVisible();
  await expect(bar(page, "black")).toContainText("alphabeta (Rust)");
  expect(python).toHaveLength(0);

  // Once the server answers, Retry brings the level's values too, not only the engines.
  await openLevel(page, /Medium/);
  await expect(dialog.getByRole("button", { name: "Retry" })).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(1000); // whatever else was asked meanwhile has failed as well
  down = false;
  await dialog.getByRole("button", { name: "Retry" }).click();
  await expect(dialog.locator("#param-depth")).toHaveValue("6");
  await expect(dialog.getByText(/default values could not be loaded/)).toHaveCount(0);
});

test("a single named server: looks as before, but a change is saved with its server", async ({ page }) => {
  await stubTwoServers(page);
  await page.route("**/config.json", (route) =>
    route.fulfill({
      json: {
        apis: [{ id: "python", label: "Python", base: "/api" }],
        defaultLevel: "hard",
        levels: [{ id: "hard", brain: "alphabeta", overrides: {}, typicalSeconds: 0 }],
      },
    }),
  );
  await page.goto("/");
  const dialog = await openLevel(page, /Hard/);
  await dialog.getByLabel("Algorithm").selectOption("negamax");
  await expect(dialog.locator("optgroup")).toHaveCount(0);
  await expect(dialog.getByTestId("level-server")).toHaveCount(0);
  const saved = () => page.evaluate(() => JSON.parse(localStorage.getItem("gomoku.levels") ?? "{}"));
  // So a second server listed before it later does not take the level over.
  expect(await saved()).toEqual({ hard: { api: "python", brain: "negamax", overrides: {} } });
  await dialog.locator("#param-depth").fill("5");
  expect(await saved()).toEqual({ hard: { api: "python", brain: "negamax", overrides: { depth: 5 } } });
  await dialog.getByRole("button", { name: "Close" }).click();
  await startGame(page, "Human", "Computer");
  await expect(bar(page, "white")).not.toContainText("Python");
});

// --- Idle disk defragmenter (#120) ---------------------------------------

const defragPanel = (page: Page) => page.getByTestId("defrag-panel");
const defragStones = (page: Page) => page.getByTestId("defrag-stone");
const defragPercent = async (page: Page) =>
  Number(await defragPanel(page).getByRole("progressbar").getAttribute("aria-valuenow"));
const kinds = (page: Page) => defragStones(page).evaluateAll((els) => els.map((e) => e.getAttribute("data-kind")));

/** Open the page with a fake clock, so the 30 s wait takes no real time. */
async function openIdle(page: Page) {
  await stubEngine(page, [[0, 0]]);
  await page.clock.install();
  await page.goto("/");
  // The app renders after config and texts load; the wait starts from there.
  await expect(status(page)).toHaveText("Press New game to start.");
}

test("defrag: no start popup; 30 s idle fills the board with a random fragmented disk", async ({ page }) => {
  await openIdle(page);
  await expect(page.getByText("Press to start")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "New game" }).filter({ visible: true })).toBeEnabled();
  await page.clock.runFor(29_000);
  await expect(defragPanel(page)).toHaveCount(0);
  await page.clock.runFor(1_000);
  await expect(defragPanel(page)).toBeVisible();
  await expect(defragPanel(page).getByRole("heading")).toHaveText("Defragmenting Gomoku");
  await expect(defragStones(page)).toHaveCount(15 * 15);
  const first = await kinds(page);
  expect(first).toContain("unoptimized");
  expect(first).toContain("free");
  expect(first).toContain("unmovable");

  // Another load, another layout.
  await page.reload();
  await expect(status(page)).toHaveText("Press New game to start.");
  await page.clock.runFor(30_000);
  await expect(defragStones(page)).toHaveCount(15 * 15);
  expect(await kinds(page)).not.toEqual(first);
  // The game itself is untouched.
  await expect(moveItems(page)).toHaveCount(0);
  await expect(status(page)).toHaveText("Press New game to start.");
});

test("defrag: any input before 30 s restarts the wait", async ({ page }) => {
  await openIdle(page);
  await page.clock.runFor(20_000);
  await page.keyboard.press("Shift");
  await page.clock.runFor(20_000);
  await expect(defragPanel(page)).toHaveCount(0);
  await page.locator("h1").click();
  await page.clock.runFor(29_000);
  await expect(defragPanel(page)).toHaveCount(0);
  await page.clock.runFor(1_000);
  await expect(defragPanel(page)).toBeVisible();
});

test("defrag: progress runs, Pause holds it, Resume continues, Stop → Exit clears the board", async ({ page }) => {
  await openIdle(page);
  await page.clock.runFor(30_000);
  const panel = defragPanel(page);
  await expect(panel).toBeVisible();
  await page.clock.runFor(10_000);
  const running = await defragPercent(page);
  expect(running).toBeGreaterThan(0);
  await expect(panel.getByTestId("defrag-progress")).toHaveText(`${running}% Complete`);

  await panel.getByRole("button", { name: "Pause" }).click();
  const paused = await defragPercent(page);
  await page.clock.runFor(10_000);
  expect(await defragPercent(page)).toBe(paused);
  await panel.getByRole("button", { name: "Resume" }).click();
  await page.clock.runFor(10_000);
  expect(await defragPercent(page)).toBeGreaterThan(paused);

  await panel.getByRole("button", { name: "Legend" }).click();
  await expect(panel.getByRole("list", { name: "Legend" }).getByRole("listitem")).toHaveCount(6);

  await panel.getByRole("button", { name: "Stop" }).click();
  await expect(panel).toHaveAttribute("data-status", "stopped");
  await expect(panel.getByRole("status")).toHaveText(/stopped/);
  // Focus moves to the prompt, not back to the top of the page.
  await expect(panel.getByRole("button", { name: "Resume" })).toBeFocused();
  await panel.getByRole("button", { name: "Exit" }).click();
  await expect(defragPanel(page)).toHaveCount(0);
  await expect(defragStones(page)).toHaveCount(0);
  await expect(page.getByTestId("stone")).toHaveCount(0);
  await expect(moveItems(page)).toHaveCount(0);
  await expect(bar(page, "black")).toBeVisible();
  await expect(page.getByRole("button", { name: "New game" }).filter({ visible: true }).first()).toBeFocused();
  // The wait starts again.
  await page.clock.runFor(29_000);
  await expect(defragPanel(page)).toHaveCount(0);
  await page.clock.runFor(1_000);
  await expect(defragPanel(page)).toHaveAttribute("data-status", "running");
});

test("defrag: runs to 100%, OK clears the board and the wait starts again", async ({ page }) => {
  await openIdle(page);
  await page.clock.runFor(30_000);
  await expect(defragPanel(page)).toBeVisible();
  await defragPanel(page).getByRole("button", { name: "Legend" }).click();
  await expect(defragPanel(page).getByRole("list", { name: "Legend" })).toBeVisible();
  // The live region is mounted, empty, before the end, and the same element after it.
  await expect(defragPanel(page).getByRole("status")).toHaveText("");
  await defragPanel(page)
    .getByRole("status")
    .evaluate((el) => el.setAttribute("data-mark", "same"));
  await page.clock.runFor(10 * 60_000);
  await expect(defragPanel(page)).toHaveAttribute("data-status", "done");
  await expect(defragPanel(page).getByRole("status")).toHaveAttribute("data-mark", "same");
  await expect(defragPanel(page).getByRole("status")).toHaveText(/complete/);
  // The "complete" prompt has no Legend button, so the legend is hidden.
  await expect(defragPanel(page).getByRole("list", { name: "Legend" })).toHaveCount(0);
  await expect(defragPanel(page).getByRole("button", { name: "OK" })).toBeFocused();
  const done = await kinds(page);
  expect(done).not.toContain("unoptimized");
  expect(done).toContain("optimized");
  await defragPanel(page).getByRole("button", { name: "OK" }).click();
  await expect(defragPanel(page)).toHaveCount(0);
  await expect(defragStones(page)).toHaveCount(0);
  await expect(page.getByTestId("stone")).toHaveCount(0);
  await expect(bar(page, "black")).toBeVisible();
  await expect(status(page)).toHaveText("Press New game to start.");
  await expect(page.getByRole("button", { name: "New game" }).filter({ visible: true }).first()).toBeFocused();
  // An empty board, waiting for the player; left idle again, it starts over.
  await page.clock.runFor(29_000);
  await expect(defragPanel(page)).toHaveCount(0);
  await page.clock.runFor(1_000);
  await expect(defragPanel(page)).toHaveAttribute("data-status", "running");
});

test("defrag: a new game removes it; opening and cancelling the dialog does not", async ({ page }) => {
  await openIdle(page);
  await page.clock.runFor(30_000);
  await expect(defragPanel(page)).toBeVisible();
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(defragPanel(page)).toBeVisible();

  await startDefault(page);
  await expect(defragPanel(page)).toHaveCount(0);
  await expect(defragStones(page)).toHaveCount(0);
  await expect(page.getByTestId("stone")).toHaveCount(0);
  await expect(status(page)).toHaveText(/Your move/);
  // Once a game has started it never comes back.
  await page.clock.runFor(120_000);
  await expect(defragPanel(page)).toHaveCount(0);
});

test("defrag: idleDefragSeconds 0 in config.json turns it off", async ({ page }) => {
  await page.route("**/config/config.json", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), idleDefragSeconds: 0 } });
  });
  await openIdle(page);
  await page.clock.runFor(120_000);
  await expect(defragPanel(page)).toHaveCount(0);
});

test("defrag: starting by itself does not move focus", async ({ page }) => {
  await openIdle(page);
  const newGame = page.getByRole("button", { name: "New game" }).filter({ visible: true }).first();
  // Focus without a key or pointer event, so the idle wait keeps running.
  await newGame.evaluate((el) => (el as HTMLElement).focus());
  await page.clock.runFor(30_000);
  await expect(defragPanel(page)).toBeVisible();
  await expect(newGame).toBeFocused();
});

test("defrag: Stop → Resume keeps focus and legend, and announces through one live region", async ({ page }) => {
  await openIdle(page);
  await page.clock.runFor(30_000);
  const panel = defragPanel(page);
  await expect(panel).toBeVisible();
  const live = panel.getByRole("status");
  const legend = panel.getByRole("list", { name: "Legend" });

  // While running: the live region is there and empty.
  await expect(live).toHaveCount(1);
  await expect(live).toHaveText("");
  await live.evaluate((el) => el.setAttribute("data-mark", "same"));
  await panel.getByRole("button", { name: "Legend" }).click();
  await expect(legend).toBeVisible();

  await panel.getByRole("button", { name: "Stop" }).click();
  // The same element now holds the message; the legend is hidden.
  await expect(live).toHaveAttribute("data-mark", "same");
  await expect(live).toHaveText(/stopped/);
  await expect(legend).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "Resume" })).toBeFocused();

  // Keyboard, as the user this fix is for: Enter on the focused Resume.
  await page.keyboard.press("Enter");
  await expect(panel).toHaveAttribute("data-status", "running");
  await expect(panel.getByRole("button", { name: "Pause" })).toBeFocused();
  await expect(legend).toBeVisible();
  await expect(live).toHaveAttribute("data-mark", "same");
  await expect(live).toHaveText("");
});

/** Where the board and the player bars sit, rounded to whole pixels. */
async function layout(page: Page) {
  return page.evaluate(() => {
    const box = (sel: string) => {
      const r = document.querySelector(sel)?.getBoundingClientRect();
      if (!r) throw new Error(`${sel} not found`);
      return r;
    };
    return {
      boardTop: Math.round(box("[role=application]").top),
      white: Math.round(box("[data-testid=player-white]").height),
      black: Math.round(box("[data-testid=player-black]").height),
    };
  });
}

test.describe("the board does not move when the game ends (#128)", () => {
  test("White wins", async ({ page }) => {
    // The engine (Black) scatters its stones; the human (White) lines up five.
    await stubEngine(page, [
      [0, 0],
      [0, 2],
      [0, 4],
      [0, 6],
      [0, 8],
      [2, 0],
    ]);
    await startGame(page, "Computer", "Human");
    for (let i = 0; i < 5; i++) {
      await expect(moveItems(page)).toHaveCount(2 * i + 1);
      if (i === 4) {
        await expect(status(page)).toHaveText(/Your move/);
        const before = await layout(page);
        await tap(page, 7, 3 + i);
        await expect(bar(page, "white")).toContainText("Wins");
        expect(await layout(page)).toEqual(before);
      } else {
        await tap(page, 7, 3 + i);
      }
    }
  });

  test("Black wins", async ({ page }) => {
    await stubEngine(page, [
      [0, 0],
      [0, 1],
      [0, 2],
      [0, 3],
    ]);
    await startGame(page, "Human", "Computer");
    for (let i = 0; i < 4; i++) {
      await expect(moveItems(page)).toHaveCount(2 * i);
      await tap(page, 7, 3 + i);
    }
    await expect(moveItems(page)).toHaveCount(8);
    await expect(status(page)).toHaveText(/Your move/);
    const before = await layout(page);
    await tap(page, 7, 7);
    await expect(bar(page, "black")).toContainText("Wins");
    expect(await layout(page)).toEqual(before);
  });

  test("resign", async ({ page }) => {
    await stubEngine(page, [[0, 0]]);
    await startGame(page, "Human", "Computer");
    await tap(page, 7, 7);
    await expect(status(page)).toHaveText(/Your move/);
    const before = await layout(page);
    await page.getByRole("button", { name: "Resign" }).filter({ visible: true }).click();
    await page.getByRole("dialog", { name: "Resign the game?" }).getByRole("button", { name: "Resign" }).click();
    await expect(bar(page, "black")).toContainText("Resigned");
    expect(await layout(page)).toEqual(before);
  });

  test("draw", async ({ page }) => {
    // A 13×13 board that nobody can win: fill it to a draw.
    const size = 13;
    await page.goto("/");
    await page.evaluate(
      (s) =>
        localStorage.setItem(
          "gomoku.settings",
          JSON.stringify({
            size: s,
            winLength: 99,
            black: { kind: "human", preset: "hard" },
            white: { kind: "human", preset: "hard" },
          }),
        ),
      size,
    );
    await page.reload();
    await startDefault(page);
    const board = page.getByRole("application");
    const box = await board.boundingBox();
    if (!box) throw new Error("board not visible");
    const span = size + 1; // size - 1 gaps + 2 margin cells
    const isTouch = await page.evaluate(() => matchMedia("(pointer: coarse)").matches);
    const play = async (k: number) => {
      const x = box.x + ((1 + (k % size)) / span) * box.width;
      const y = box.y + ((1 + Math.floor(k / size)) / span) * box.height;
      if (isTouch) await page.touchscreen.tap(x, y);
      else await page.mouse.click(x, y);
    };
    const last = size * size - 1;
    for (let k = 0; k < last; k++) await play(k);
    await expect(moveItems(page)).toHaveCount(last);
    const before = await layout(page);
    await play(last);
    await expect(bar(page, "white")).toContainText("Draw");
    expect(await layout(page)).toEqual(before);
  });
});

// --- Own levels (#251) ------------------------------------------------------

test("own levels: add, name, play, delete during the game", async ({ page }) => {
  const { python, rust } = await stubTwoServers(page);
  await page.goto("/");
  const dialog = await openLevel(page, /Hard/);
  // The shipped levels cannot be renamed or deleted.
  await expect(dialog.getByLabel("Name")).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "Delete level" })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "Restore this level" })).toBeVisible();

  // A copy of the level on view, with its name ready to be typed over.
  await dialog.getByLabel("Algorithm").selectOption("rust/alphabeta");
  await expect(dialog.locator("#param-depth")).toHaveValue("6"); // the server's values are here
  await dialog.locator("#param-depth").fill("5");
  await dialog.getByRole("button", { name: "Add level" }).click();
  const name = dialog.getByLabel("Name", { exact: true });
  await expect(name).toBeFocused();
  await page.keyboard.type("Rust sprint");
  await page.keyboard.press("Enter");
  await expect(dialog.getByRole("tab", { name: "Rust sprint" })).toHaveAttribute("aria-selected", "true");
  await expect(dialog.getByLabel("Algorithm")).toHaveValue("rust/alphabeta");
  await expect(dialog.locator("#param-depth")).toHaveValue("5");
  await expect(dialog.getByRole("button", { name: "Restore this level" })).toHaveCount(0);
  await dialog.locator("#param-depth").fill("3");

  // "Restore all" is about the shipped levels only.
  await dialog.getByRole("button", { name: "Restore all" }).click();
  await expect(dialog.getByRole("tab")).toHaveText(["Medium", "Hard", "Rust sprint"]);
  await expect(dialog.locator("#param-depth")).toHaveValue("3");
  await dialog.getByRole("button", { name: "Close" }).click();
  await page.reload(); // saved in this browser

  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const newGame = page.getByRole("dialog");
  const black = newGame.getByRole("group", { name: /Black/ });
  await black.getByText("Computer", { exact: true }).click();
  // Its think time is unknown: the engine stands there.
  const list = levelList(page, "Black");
  await expect(list.locator("option")).toHaveText(["Medium · < 1 s", "Hard · < 1 s", "Rust sprint · alphabeta (Rust)"]);
  await list.selectOption("Rust sprint · alphabeta (Rust)");
  await newGame.getByRole("group", { name: /White/ }).getByText("Human", { exact: true }).click();
  await newGame.getByRole("button", { name: "Start" }).click();
  await expect(bar(page, "black")).toContainText("Computer · Rust sprint · alphabeta (Rust)");
  await expect.poll(() => rust.length).toBe(1);
  expect(rust[0]).toMatchObject({ brain: "alphabeta", brain_overrides: { depth: 3 } });
  expect(python).toHaveLength(0);

  // Renamed: the running game and the saved choice stay on it.
  await openLevel(page, /Rust sprint/);
  await name.fill("Marathon");
  await name.press("Enter");
  await expect(bar(page, "black")).toContainText("Computer · Marathon · alphabeta (Rust)");
  await dialog.getByRole("button", { name: "Close" }).click();
  await page.reload();
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  await expect(list.locator("option:checked")).toHaveText("Marathon · alphabeta (Rust)");
  await newGame.getByRole("button", { name: "Start" }).click();
  await expect.poll(() => rust.length).toBe(2);
  await expect(moveItems(page)).toHaveCount(1);

  // Deleted after a confirmation: the game goes on with the default level.
  await openLevel(page, /Marathon/);
  await dialog.getByRole("button", { name: "Delete level" }).click();
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog.getByRole("button", { name: "Delete level" })).toBeFocused();
  await expect(dialog.getByRole("tab", { name: "Marathon" })).toBeVisible();
  await dialog.getByRole("button", { name: "Delete level" }).click();
  await dialog.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(dialog.getByRole("tab")).toHaveText(["Medium", "Hard"]);
  await expect(dialog.getByRole("tab", { name: "Medium" })).toHaveAttribute("aria-selected", "true");
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(bar(page, "black")).toContainText("Computer · Medium · alphabeta (Python)");
  await tap(page, 7, 7);
  await expect.poll(() => python.length).toBe(1);
  expect(python[0]).toMatchObject({ brain_overrides: { depth: 2 } });
  expect(rust).toHaveLength(2);
  await page.reload();
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  await expect(list).toHaveValue("medium");
});

test("own levels: a name that cannot be used is explained and not saved", async ({ page }) => {
  await stubTwoServers(page);
  await page.goto("/");
  const dialog = await openLevel(page, /Hard/);
  await dialog.getByRole("button", { name: "Add level" }).click();
  const name = dialog.getByLabel("Name", { exact: true });
  await name.fill("Mine");
  await name.press("Enter");
  for (const [text, reason] of [
    ["  ", "Enter a name."],
    ["x".repeat(25), "Use at most 24 characters."],
    ["hard", "Another level has this name."],
  ] as const) {
    // Key by key: the valid names on the way ("har") are not saved either.
    await name.press("ControlOrMeta+a");
    await name.press("Backspace");
    await name.pressSequentially(text);
    await expect(dialog.getByRole("alert")).toHaveText(reason);
    await expect(name).toHaveAttribute("aria-invalid", "true");
    // Closing the window drops it.
    await dialog.getByRole("button", { name: "Close" }).click();
    await page.getByRole("button", { name: "Difficulty levels" }).click();
    await expect(dialog.getByRole("tab")).toHaveText(["Medium", "Hard", "Mine"]);
    await expect(name).toHaveValue("Mine");
    await expect(dialog.getByRole("alert")).toHaveCount(0);
  }
  // Escape closes the window too, and keeps a good name.
  await name.fill("Ours");
  await name.press("Escape");
  await page.getByRole("button", { name: "Difficulty levels" }).click();
  await expect(dialog.getByRole("tab")).toHaveText(["Medium", "Hard", "Ours"]);
});

test("own levels: a click right after typing a name is not lost", async ({ page }) => {
  await stubTwoServers(page);
  await page.goto("/");
  const dialog = await openLevel(page, /Hard/);
  const add = dialog.getByRole("button", { name: "Add level" });
  await add.click();
  for (const name of ["I", "Blitz", "Lunch break game", "A name as long as it gets"].map((n) => n.slice(0, 24))) {
    await dialog.getByLabel("Name", { exact: true }).fill(name);
    // The tab takes the typed name, and its width, one render after the field.
    await expect(dialog.getByRole("tab", { selected: true })).toHaveText(name);
    const box = await add.boundingBox();
    if (!box) throw new Error("no Add level button");
    // The press leaves the field and saves the name; nothing may move before the release.
    await page.mouse.move(box.x + box.width - 3, box.y + box.height / 2);
    await page.mouse.down();
    await expect.poll(() => page.evaluate(() => localStorage.getItem("gomoku.ownLevels"))).toContain(name);
    expect(await add.boundingBox()).toEqual(box);
    await page.mouse.up();
    await expect(dialog.getByRole("tab", { selected: true })).toHaveText("New level");
  }
});

test("own levels: one deleted in another tab leaves the default level chosen", async ({ page, context }) => {
  await stubTwoServers(page);
  await page.goto("/");
  await page.evaluate(() => {
    const own = [{ id: "own-1", label: "Mine", brain: "alphabeta", overrides: {} }];
    localStorage.setItem("gomoku.ownLevels", JSON.stringify(own));
  });
  await page.reload();
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const list = levelList(page, "White");
  await list.selectOption("own-1");
  await expect(list).toHaveValue("own-1");
  const other = await context.newPage();
  await other.goto("/");
  await other.evaluate(() => localStorage.removeItem("gomoku.ownLevels"));
  await expect(list.locator("option")).toHaveCount(2);
  await expect(list).toHaveValue("medium");
});

test("own levels: many with long names fit in both windows", async ({ page }) => {
  await stubTwoServers(page);
  const own = Array.from({ length: 8 }, (_, i) => ({
    id: `own-${i}`,
    label: i % 2 ? `Level number ${i}` : `${i}${"W".repeat(23)}`,
    api: "rust",
    brain: "alphabeta",
    overrides: {},
  }));
  await page.addInitScript((l) => localStorage.setItem("gomoku.ownLevels", l), JSON.stringify(own));
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/");
  const dialog = await openLevel(page, /0WWW/);
  await expect(dialog.getByRole("tab")).toHaveCount(10);
  await dialog.getByRole("button", { name: "Delete level" }).click();
  const overflow = () =>
    page.evaluate(() =>
      [...document.querySelectorAll("dialog[open], dialog[open] *")]
        // Text for screen readers and cut (truncated) text are meant to be clipped; a text field scrolls.
        .filter((e) => e.tagName !== "INPUT")
        .filter((e) => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== "hidden")
        .filter((e) => getComputedStyle(e).display !== "inline")
        .map((e) => e.outerHTML.slice(0, 200)),
    );
  expect(await overflow()).toEqual([]);
  await dialog.getByRole("button", { name: "Close" }).click();
  await page.getByRole("button", { name: "New game" }).filter({ visible: true }).first().click();
  const newGame = page.getByRole("dialog");
  await newGame.getByRole("group", { name: /Black/ }).getByText("Computer", { exact: true }).click();
  expect(await overflow()).toEqual([]);
  for (const colour of ["Black", "White"] as const) await levelList(page, colour).selectOption("own-0");
  expect(await overflow()).toEqual([]);
  // The number of levels does not make the window longer: Start needs no scrolling.
  const start = newGame.getByRole("button", { name: "Start" });
  await expect(start).toBeInViewport({ ratio: 1 });
  await start.click();
  await expect(newGame).toBeHidden();
});

// --- Saving and loading games (#253) ----------------------------------------

const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true }).filter({ visible: true });
/** What the page says about loading, under the visible buttons. */
const loadNote = (page: Page, text: string | RegExp) =>
  page.getByRole("status").filter({ visible: true }).filter({ hasText: text });

/** Press Save game: the file's name and text. */
async function saveGame(page: Page) {
  const download = page.waitForEvent("download");
  await button(page, "Save game").click();
  const file = await download;
  return { name: file.suggestedFilename(), text: await readFile(await file.path(), "utf8") };
}

/** Press Load game and choose a file with `text`. */
async function loadGame(page: Page, text: string) {
  const chooser = page.waitForEvent("filechooser");
  await button(page, "Load game").click();
  await (await chooser).setFiles({ name: "game.json", mimeType: "application/json", buffer: Buffer.from(text) });
}

const fixture = (name: string) => readFile(new URL(`../src/game/fixtures/${name}.json`, import.meta.url), "utf8");

test("save and load: a finished game comes back step by step, without asking an engine", async ({ page }) => {
  const requests = await stubEngine(page, [
    [0, 0],
    [0, 1],
    [0, 2],
    [0, 3],
  ]);
  await page.goto("/");
  await expect(button(page, "Save game")).toBeDisabled();
  await startGame(page, "Human", "Computer");
  for (let i = 0; i < 5; i++) {
    await expect(moveItems(page)).toHaveCount(2 * i);
    await tap(page, 7, 3 + i);
  }
  await expect(status(page)).toHaveText(/You won!/);
  const { name, text } = await saveGame(page);
  expect(name).toMatch(/^gomoku_\d{8}_\d{6}\.json$/);
  expect(JSON.parse(text)).toMatchObject({ format_version: 1, result: { winner: 1 } });

  await page.reload();
  const asked = requests.length;
  await expect(status(page)).toHaveText("Press New game to start.");
  // Every status text on the way: the result must not flash past (or be read out).
  await page.evaluate(() => {
    const el = document.querySelector("[data-testid=game-status]") as Element;
    const seen: (string | null)[] = [];
    Object.assign(window, { seen });
    new MutationObserver(() => seen.push(el.textContent)).observe(el, {
      childList: true,
      characterData: true,
      subtree: true,
    });
  });
  await loadGame(page, text);
  await expect(moveItems(page)).toHaveCount(9);
  // It opens at the first move and keeps the result for the last one.
  await expect(page.getByTestId("stone")).toHaveCount(1);
  await expect(status(page)).toHaveText("Loaded game");
  expect(await page.evaluate(() => (window as unknown as { seen: string[] }).seen)).toEqual(["Loaded game"]);
  await expect(bar(page, "black")).not.toContainText("Wins");
  await expect(bar(page, "black")).toContainText("Human");
  await expect(bar(page, "white")).toContainText("Computer · Hard · alphabeta (Python)");

  await button(page, "Next move").click();
  await expect(page.getByTestId("stone")).toHaveCount(2);
  await page.keyboard.press("ArrowRight");
  await expect(page.getByTestId("stone")).toHaveCount(3);
  await moveItems(page).nth(4).getByRole("button").click();
  await expect(page.getByTestId("stone")).toHaveCount(5);
  await button(page, "Latest move").click();
  await expect(page.getByTestId("winning-stone")).toHaveCount(5);
  await expect(status(page)).toHaveText("Black wins");
  await expect(bar(page, "black")).toContainText("Wins");

  // Only looked at: nothing to play on, take back or save again.
  await expect(button(page, "Play on")).toHaveCount(0);
  await expect(button(page, "Undo")).toHaveCount(0);
  await expect(button(page, "Save game")).toBeDisabled();
  await tap(page, 12, 12);
  await expect(moveItems(page)).toHaveCount(9);
  expect(requests).toHaveLength(asked);
});

test("save and load: an unfinished game is played on against an engine and saved again", async ({ page }) => {
  const requests = await stubEngine(page, [[0, 0]]);
  await startGame(page, "Human", "Human");
  await tap(page, 7, 7);
  await tap(page, 6, 6);
  await tap(page, 8, 8);
  await expect(moveItems(page)).toHaveCount(3);
  const { text } = await saveGame(page);
  expect(JSON.parse(text)).toMatchObject({ ended_at: null, result: null });

  await page.reload();
  await loadGame(page, text);
  await expect(loadNote(page, "Press Play on")).toBeVisible();
  await button(page, "Play on").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading")).toHaveText("Play on");
  await expect(dialog.getByText("Board", { exact: true })).toHaveCount(0);
  await dialog.getByRole("group", { name: /White/ }).getByText("Computer", { exact: true }).click();
  expect(requests).toHaveLength(0);
  await dialog.getByRole("button", { name: "Start" }).click();

  // The button that opened the dialog is gone: the focus goes to New game.
  await expect(button(page, "New game")).toBeFocused();
  // White, now an engine, answers the last loaded move.
  await expect(moveItems(page)).toHaveCount(4);
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({ side_to_move: 2 });
  await expect(status(page)).toHaveText(/Your move/);
  await tap(page, 9, 9);
  await expect(moveItems(page).nth(4)).toContainText("J10");
  const again = JSON.parse((await saveGame(page)).text);
  expect(again.started_at).toBe(JSON.parse(text).started_at);
  expect(again.moves.slice(0, 3)).toEqual(JSON.parse(text).moves);
  expect(again.moves.length).toBeGreaterThanOrEqual(5);
  expect(again.players.map((p: { provider: string }) => p.provider)).toEqual(["human", "alphabeta"]);
});

test("save: each engine's settings and build, as its server says them with a move", async ({ page }) => {
  await stubTwoServers(page);
  const rust = {
    settings: { depth: 6, lmr: true, time_limit_s: 10 },
    engine: { name: "gomoku-rs", version: "0.1.0", revision: "0123abc" },
  };
  await page.route("**/api-rust/v1/move", (route) =>
    route.fulfill({ json: { move: { row: 9, col: 9, position: "" }, brain: "alphabeta", diagnostics: null, ...rust } }),
  );
  await page.goto("/");
  const levels = await openLevel(page, /Hard/);
  await levels.getByLabel("Algorithm").selectOption("rust/alphabeta");
  await levels.getByRole("button", { name: "Close" }).click();
  await button(page, "New game").click();
  const dialog = page.getByRole("dialog");
  for (const colour of ["Black", "White"] as const)
    await dialog.getByRole("group", { name: colour }).getByText("Computer", { exact: true }).click();
  await levelList(page, "Black").selectOption("medium");
  await levelList(page, "White").selectOption("hard");
  await dialog.getByRole("button", { name: "Start" }).click();
  await expect(moveItems(page).nth(1)).toBeVisible();

  const { players } = JSON.parse((await saveGame(page)).text);
  // This stub is a server from before the replies named the build: only what the level changes.
  expect(players[0]).toEqual({
    stone: 1,
    provider: "alphabeta",
    settings: { depth: 2, level: "Medium", level_id: "medium", server: "Python" },
    engine: null,
  });
  expect(players[1]).toEqual({
    stone: 2,
    provider: "alphabeta",
    settings: { ...rust.settings, level: "Hard", level_id: "hard", server: "Rust" },
    engine: rust.engine,
  });
});

test("save: a level edited while the engine thinks does not change who played that move", async ({ page }) => {
  await stubTwoServers(page);
  let answer = () => {};
  const edited = new Promise<void>((resolve) => {
    answer = resolve;
  });
  await page.route("**/api/v1/move", async (route) => {
    await edited;
    await route.fulfill({ json: { move: { row: 0, col: 0, position: "" }, brain: "alphabeta", diagnostics: null } });
  });
  await startGame(page, "Human", "Computer");
  const asked = page.waitForRequest("**/api/v1/move");
  await tap(page, 7, 7);
  await asked;
  const levels = await openLevel(page, /Hard/);
  await levels.getByLabel("Algorithm").selectOption("rust/alphabeta");
  await levels.getByRole("button", { name: "Close" }).click();
  answer();
  await expect(moveItems(page)).toHaveCount(2);
  const server = async () => JSON.parse((await saveGame(page)).text).players[1];
  expect(await server()).toMatchObject({ settings: { server: "Python" } });
  await tap(page, 8, 8);
  await expect(moveItems(page)).toHaveCount(4);
  expect(await server()).toMatchObject({
    settings: { server: "Rust" },
    earlier: [{ until_move: 2, settings: { server: "Python" } }],
  });
});

test("save: also while the engine's server is down", async ({ page }) => {
  await page.route("**/api/v1/move", (route) => route.fulfill({ status: 502, body: "{}" }));
  await startGame(page, "Human", "Computer");
  await tap(page, 7, 7);
  await expect(bar(page, "white").getByRole("button", { name: "Retry" })).toBeVisible();
  const { players, moves } = JSON.parse((await saveGame(page)).text);
  expect(moves).toHaveLength(1);
  expect(players[1]).toMatchObject({ provider: "alphabeta", engine: null });
});

/** A game against an engine as the website saves it, one move each; the engine is White. */
function savedGame(change: { settings?: object; engine?: object | null } = {}) {
  const move = (number: number, stone: number, row: number, col: number) => ({
    number,
    stone,
    move: { row, col, position: "" },
    timestamp: "2026-12-24T08:31:40.000Z",
    think_time_ms: 1000,
  });
  return JSON.stringify({
    format_version: 1,
    started_at: "2026-12-24T08:31:33.000Z",
    ended_at: null,
    game_config: { board_size: 15, win_length: 5 },
    players: [
      { stone: 1, provider: "human", settings: {} },
      {
        stone: 2,
        provider: "threat",
        settings: { ...FILE_SETTINGS, ...change.settings, level: "My Master", level_id: "own-gone", server: "Python" },
        engine: change.engine === undefined ? FILE_ENGINE : change.engine,
      },
    ],
    moves: [move(1, 1, 7, 7), move(2, 2, 6, 6), move(3, 1, 8, 8)],
    result: null,
  });
}
const FILE_SETTINGS = { depth: 4, time_limit_s: 3 };
const FILE_ENGINE = { name: "gomoku", version: "0.9.0", revision: "4438862c0a9f6b7e5d3c2b1a0f9e8d7c6b5a4938" };

/** The Python server's answers about `threat`: `check` is the reply to the question about a file's settings. */
async function stubThreat(page: Page, check: { status?: number; json: object }) {
  const asked: unknown[] = [];
  await page.route("**/api/v1/brains/threat/settings", async (route) => {
    const known = { name: "threat", type: "threat", settings: FILE_SETTINGS, engine: FILE_ENGINE };
    if (route.request().method() === "GET") return route.fulfill({ json: known });
    asked.push(route.request().postDataJSON());
    return route.fulfill({ ...check, json: { ...known, ...check.json } });
  });
  return asked;
}

/** Load `text` and press Play on. */
async function openPlayOn(page: Page, text: string) {
  await page.goto("/");
  await loadGame(page, text);
  await button(page, "Play on").click();
  const dialog = page.getByRole("dialog");
  const white = dialog.getByRole("group", { name: "White" });
  return { dialog, white, note: white.getByRole("status"), start: dialog.getByRole("button", { name: "Start" }) };
}

test("play on: the engine of the file goes on with its settings, those added since from the server", async ({
  page,
}) => {
  const requests = await stubEngine(page, [
    [0, 0],
    [0, 1],
  ]);
  const settings = { ...FILE_SETTINGS, time_limit_s: 2, lmr: true };
  const engine = { ...FILE_ENGINE, revision: "f".repeat(40) };
  const asked = await stubThreat(page, { json: { settings, engine } });
  const { white, note, start } = await openPlayOn(page, savedGame());
  await expect(levelList(page, "White")).toHaveValue("");
  await expect(levelList(page, "White").locator("option:checked")).toHaveText("As in the file · My Master");
  await expect(note).toContainText("may have changed since this game");
  await expect(note).toContainText("New settings, with the server's values: lmr: true.");
  await expect(note).toContainText("On this server: time_limit_s: 2 instead of 3.");
  expect(asked).toEqual([{ brain_overrides: FILE_SETTINGS }]);
  // The levels are still there, and a way back.
  await levelList(page, "White").selectOption("easy");
  await expect(note).toBeEmpty();
  await levelList(page, "White").selectOption("");
  await expect(white.getByText("lmr: true")).toBeVisible();
  await start.press("Enter");

  await expect(moveItems(page)).toHaveCount(4);
  expect(requests).toMatchObject([{ side_to_move: 2, brain: "threat", brain_overrides: settings }]);
  await expect(bar(page, "white")).toContainText("Computer · My Master · threat (Python)");
  const { players } = JSON.parse((await saveGame(page)).text);
  // This stub's moves do not name the build: the settings asked for.
  expect(players[1].settings).toEqual({ ...settings, level: "My Master", level_id: "own-gone", server: "Python" });
});

test("play on: the same engine as in the file needs no note", async ({ page }) => {
  await stubThreat(page, { json: {} });
  const { note, start } = await openPlayOn(page, savedGame());
  await expect(start).toBeEnabled();
  await expect(note).toBeEmpty();
});

test("play on: a setting that is gone is named and Start waits for a choice", async ({ page }) => {
  const requests = await stubEngine(page, [[0, 0]]);
  const detail = { error: "invalid_brain_overrides", message: "", fields: ["depth", "old_knob"] };
  await stubThreat(page, { status: 422, json: { detail } });
  const text = savedGame({ settings: { depth: 99, old_knob: "x".repeat(300) } });
  const { dialog, white, note, start } = await openPlayOn(page, text);
  await expect(note).toContainText("No longer fits: depth: 99, old_knob: xxx");
  await expect(start).toBeDisabled();
  await expect(levelList(page, "White").locator("option:checked")).toHaveText("Choose a level");
  // Nothing is wider than the dialog, whatever the file holds.
  expect(await dialog.evaluate((d) => d.scrollWidth - d.clientWidth)).toBeLessThanOrEqual(0);
  await white.getByText("Human", { exact: true }).click();
  await expect(start).toBeEnabled();
  await white.getByText("Computer", { exact: true }).click();
  await expect(start).toBeDisabled();
  await levelList(page, "White").selectOption("easy");
  await start.click();
  await expect(moveItems(page)).toHaveCount(4);
  expect(requests).toMatchObject([{ brain: "negamax" }]);
});

test("play on: an engine that no server has any more is named", async ({ page }) => {
  await page.route(/\/api(-rust)?\/v1\/brains\//, (route) => route.fulfill({ status: 404, json: { detail: {} } }));
  const { note, start } = await openPlayOn(page, savedGame());
  await expect(note).toContainText("No server has the engine threat (gomoku) any more");
  await expect(start).toBeDisabled();
});

test("play on: a file without full settings leaves the choice to the user", async ({ page }) => {
  const { note, start } = await openPlayOn(page, savedGame({ engine: null }));
  await expect(note).toContainText("does not hold all settings");
  await expect(start).toBeDisabled();
});

test("play on: with the server down it says so, and Retry asks again", async ({ page }) => {
  await page.route("**/api/v1/brains/**", (route) => route.fulfill({ status: 502, body: "{}" }));
  const { white, note, start } = await openPlayOn(page, savedGame());
  await expect(note).toContainText("could not be checked");
  await expect(start).toBeDisabled();
  // By keyboard: the button goes while the server is asked, the focus stays in the dialog.
  await white.getByRole("button", { name: "Retry" }).press("Enter");
  await expect(levelList(page, "White")).toBeFocused();
  await expect(note).toContainText("could not be checked");
  await stubThreat(page, { json: {} });
  await white.getByRole("button", { name: "Retry" }).click();
  await expect(start).toBeEnabled();
  await expect(note).toBeEmpty();
});

test("play on: a server that refuses the settings during the game: another player can go on", async ({ page }) => {
  await stubThreat(page, { json: {} });
  const refused = { error: "invalid_brain_overrides", message: "" };
  await page.route("**/api/v1/move", (route) => route.fulfill({ status: 422, json: { detail: refused } }));
  const { start } = await openPlayOn(page, savedGame());
  await start.click();
  await expect(bar(page, "white")).toContainText("no longer accepts this engine's settings");

  // The server was updated: now the check says what is wrong.
  await stubThreat(page, { status: 422, json: { detail: { ...refused, fields: ["depth"] } } });
  await stubEngine(page, [[0, 0]]);
  await bar(page, "white").getByRole("button", { name: "Choose another player" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("group", { name: "White" }).getByRole("status")).toContainText("depth: 4");
  await expect(dialog.getByRole("button", { name: "Start" })).toBeDisabled();
  await levelList(page, "White").selectOption("easy");
  await dialog.getByRole("button", { name: "Start" }).click();
  await expect(moveItems(page)).toHaveCount(4);
  await expect(bar(page, "white")).toContainText("Easy");
});

test("load: not during a game, and it says so", async ({ page }) => {
  await startGame(page, "Human", "Human");
  await tap(page, 7, 7);
  const load = button(page, "Load game");
  await expect(load).toHaveAttribute("aria-disabled", "true");
  let choosers = 0;
  page.on("filechooser", () => choosers++);
  // aria-disabled, not disabled: a press must explain.
  await load.click({ force: true });
  await expect(loadNote(page, "once the current one is over")).toBeVisible();
  await expect(moveItems(page)).toHaveCount(1);
  expect(choosers).toBe(0);

  await button(page, "Resign").click();
  await page.getByRole("dialog", { name: "Resign the game?" }).getByRole("button", { name: "Resign" }).click();
  await expect(loadNote(page, "once the current one is over")).toHaveCount(0);
  await loadGame(page, await fixture("cli-python"));
  await expect(bar(page, "black")).toContainText("Computer · negamax,depth=2");
});

test("load: a bad file is explained and the game on screen stays", async ({ page }) => {
  await page.goto("/");
  const win = await fixture("web-win");
  await loadGame(page, win);
  await expect(moveItems(page)).toHaveCount(9);
  await loadGame(page, "not a game");
  await expect(loadNote(page, "not a saved Gomoku game")).toBeVisible();
  const record = JSON.parse(win);
  record.moves[1].move = record.moves[0].move;
  await loadGame(page, JSON.stringify(record));
  await expect(loadNote(page, "move 2 breaks the rules")).toBeVisible();
  await expect(moveItems(page)).toHaveCount(9);
  // A good one takes the message away; its 9×9 board is not what New game offers next.
  await loadGame(page, await fixture("cli-rust"));
  await expect(page.getByRole("application", { name: /9×9/ })).toBeVisible();
  await expect(loadNote(page, "breaks the rules")).toHaveCount(0);
  await startDefault(page);
  await expect(page.getByRole("application", { name: /15×15/ })).toBeVisible();
});
