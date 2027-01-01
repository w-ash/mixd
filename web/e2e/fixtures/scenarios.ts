/**
 * Every state that the page audit captures.
 *
 * To add one, append an entry: the name is `page/state`, and `mocks` change only
 * what differs from {@link populatedApp}. Run it with `--grep "page/state"`.
 */
import type { Locator, Page } from "@playwright/test";
import { NOTHING_PLAYS } from "../../src/test/now-playing";
import {
  albumMocks,
  albumStates,
  longDiscography,
  manyAlbums,
  writableAlbum,
} from "./albums";
import {
  ARTIST_DETAIL,
  artistMocks,
  namesakePage,
  namesakeStates,
  SAME_NAME_ARTISTS,
} from "./artists";
import { fixtureId } from "./atoms";
import { ASK, chatMocks, chatStates, HALF_REPLY, longTalk } from "./chat";
import { dashboardMocks, emptyDashboard } from "./dashboard";
import { NOW_PLAYING, playerBar, playingMocks } from "./now-playing";
import {
  LONG_NAME,
  linkStates,
  pageStates,
  playlistDetailMocks,
  syncDialogStates,
} from "./playlist-detail";
import {
  importWithArtwork,
  lostAccessImport,
  PLAYLISTS,
  playlistMocks,
  taggedImport,
} from "./playlists";
import { emptyPlays, playMocks } from "./plays";
import { type ApiMocks, errorRes, json, paged, pending } from "./route-mock";
import {
  noCounts,
  noRules,
  PARTIAL_RUN_ID,
  queueStates,
  replacedRules,
  runningActivity,
  serviceMocks,
} from "./services";
import {
  albumIdOf,
  LIBRARY,
  outsideLibraryMatches,
  trackMocks,
  trackStates,
  writableLibrary,
} from "./tracks";
import {
  appleStep,
  manyMetricsRun,
  publicStep,
  RUN_ID,
  WF_A,
  workflowMocks,
} from "./workflows";

/** The whole API for a user with a full library. Every page renders from it. */
export const populatedApp: ApiMocks = {
  ...serviceMocks,
  ...dashboardMocks,
  ...trackMocks,
  ...playMocks,
  ...artistMocks,
  ...albumMocks,
  ...playlistMocks,
  ...playlistDetailMocks,
  ...workflowMocks,
  ...chatMocks,
  "GET /now-playing": json(NOTHING_PLAYS),
};

interface Scenario {
  /** `page/state`. It names the test and the image. */
  name: string;
  path: string;
  /** Endpoints that differ from {@link populatedApp}. A function keeps writes. */
  mocks?: ApiMocks | (() => ApiMocks);
  /** Runs on the settled page, before the capture. */
  act?: (page: Page) => Promise<unknown>;
  /** Capture only this element. The default is the full page. */
  region?: (page: Page) => Locator;
  /** Widths to capture, when the state exists only at some of them. */
  widths?: readonly number[];
}

/** What the scenario changes, made anew for each test. */
export const mocksOf = ({ mocks }: Scenario): ApiMocks =>
  (typeof mocks === "function" ? mocks() : mocks) ?? {};

/** Below 1024 px the app shows its mobile shell. */
const MOBILE_SHELL = [390, 820];
const DESKTOP = [1280, 1440];

// ─── Interactions ────────────────────────────────────────────────────────────

const dialog = (page: Page) => page.getByRole("dialog");

const openDialog = (button: string | RegExp) => async (page: Page) => {
  await page.getByRole("button", { name: button }).first().click();
  await dialog(page).waitFor();
};

const openFilters = async (page: Page) => {
  await page.getByRole("button", { name: /^Filters/ }).click();
  await page.getByLabel("Filter by play count").waitFor();
};

const focusSearch = async (page: Page) => {
  await page.keyboard.press("/");
  await page
    .getByRole("searchbox", { name: /^Search/ })
    .and(page.locator(":focus"))
    .waitFor();
};

const openSortMenu = async (page: Page) => {
  await page.getByRole("combobox", { name: /^Sort/ }).click();
  await page.getByRole("option", { name: "Most tracks" }).waitFor();
};

const selectWholeAlbum = async (page: Page) => {
  const boxes = page
    .getByRole("checkbox", { name: /^Select / })
    .filter({ visible: true });
  // A table has one box for them all; the cards have one each.
  const all = page.getByRole("checkbox", { name: /^Select all/ });
  if (await all.isVisible()) return all.click();
  for (const box of await boxes.all()) await box.click();
};

const hoverSyncStatus = async (page: Page) => {
  await page.getByText("Synced").first().locator("..").hover();
  await page.getByRole("tooltip").waitFor();
};

const focusScope = (page: Page) =>
  focusByKeyboard(page, page.getByRole("radio", { name: "All" }));

const hoverRename = async (page: Page) => {
  const rename = page.getByRole("button", { name: /^Rename/ });
  await rename.filter({ visible: true }).first().hover();
  await page.getByRole("tooltip").waitFor();
};

const openImportMenu = (page: Page) =>
  page.getByRole("button", { name: /^Import from/ }).click();

/** Two services can import, so the page asks which one. */
export const openImport = async (page: Page) => {
  await openImportMenu(page);
  await page.getByRole("menuitem", { name: "Spotify" }).click();
  await dialog(page).waitFor();
};

const confirmAppleImport = async (page: Page) => {
  await openImportMenu(page);
  await page.getByRole("menuitem", { name: "Apple Music" }).click();
  await page.getByRole("checkbox", { name: /^Late Night Drive/ }).click();
  await page.getByRole("button", { name: "Import 1 playlist" }).click();
  await page.getByRole("radio").waitFor();
};

const openSaveAsWorkflow = async (page: Page) => {
  // On a phone, a filter in the URL opens the sheet over the button.
  await page.keyboard.press("Escape");
  await dialog(page).waitFor({ state: "hidden" });
  await openDialog(/Save as Workflow/)(page);
  await page.getByLabel("Name", { exact: true }).fill("Late Night, Starred");
  await page.getByRole("button", { name: "Save & open editor" }).click();
  await page.getByRole("menuitem").first().waitFor();
};

const useTemplate = async (page: Page) => {
  await openDialog("From template")(page);
  await page.getByRole("button", { name: /^Hidden Gems/ }).click();
  await page.getByRole("menuitem").first().waitFor();
};

const linkApple = async (page: Page) => {
  await openDialog("Link Playlist")(page);
  await page.getByRole("combobox", { name: "Service" }).click();
  await page.getByRole("option", { name: "Apple Music" }).click();
};

const openStep = async (page: Page) => {
  await page.locator('.react-flow__node[data-id="save"]').click();
  await page.getByLabel("Most new songs").waitFor();
};

const openPublicStep = async (page: Page) => {
  await page.locator('.react-flow__node[data-id="save"]').click();
  await page.getByLabel("Public, with a link").waitFor();
};

const browseForStep = async (page: Page) => {
  await openStep(page);
  await openDialog("Browse Apple Music playlists")(page);
};

const pickForStep = async (page: Page) => {
  await browseForStep(page);
  await page.getByRole("button", { name: /^Friday Kitchen/ }).click();
  await page.getByRole("button", { name: /^Selected/ }).waitFor();
};

const openPlaylistChanges = async (page: Page) => {
  await page.getByRole("button", { name: /save/ }).click();
  await page.getByText(/^Spotify doesn't have these/).waitFor();
};

const openImportRowMenu = async (page: Page, name: string | RegExp) => {
  await openImport(page);
  await page.getByRole("button", { name }).first().click();
};

const removeTagRule = async (page: Page) => {
  await openImportRowMenu(page, /^More actions/);
  await page.getByRole("menuitem", { name: /^Remove rule/ }).click();
  await page.getByRole("button", { name: "Undo" }).waitFor();
};

const pickRulePlaylists = async (page: Page) => {
  await page.getByRole("button", { name: "Add a rule" }).click();
  // Asked only where several services have playlists.
  await page.getByRole("menuitem", { name: "Spotify playlists" }).click();
  await page.getByLabel("Select all visible playlists").click();
  await page.getByRole("button", { name: /^Continue with/ }).waitFor();
};

const chooseRuleRating = async (page: Page) => {
  await pickRulePlaylists(page);
  await page.getByRole("button", { name: /^Continue with/ }).click();
  await page.getByRole("button", { name: /^Star/ }).click();
};

const replaceRule = async (page: Page) => {
  await pickRulePlaylists(page);
  await page.getByRole("button", { name: /^Continue with/ }).click();
  await page.getByRole("button", { name: /^Yah/ }).click();
  await page.getByText("Change to Yah").waitFor();
};

const scheduleExport = async (page: Page) => {
  const card = page.getByRole("region", { name: "Likes to Last.fm" });
  await card.getByRole("button", { name: "Set a schedule" }).click();
  await card.getByRole("button", { name: "Schedule", exact: true }).click();
  await dialog(page).waitFor();
};

const askBeforeExport = async (page: Page) => {
  await page.getByRole("button", { name: "Update likes" }).first().click();
  await page.getByLabel("How many to send now").waitFor();
};

const selectEveryImport = async (page: Page) => {
  await openImport(page);
  await page.getByLabel("Select all visible playlists").click();
  await page.getByText("3 of 3 selected").waitFor();
};

const openLostPlaylistMenu = async (page: Page) => {
  await openImportRowMenu(page, "More actions for Unavailable playlist");
  await page.getByRole("menuitem", { name: /^Remove rule/ }).waitFor();
};

const focusUndo = async (page: Page) => {
  await removeTagRule(page);
  // An open menu hides the dialog from `getByRole`.
  await page.getByRole("menu").waitFor({ state: "hidden" });
  await page.keyboard.press("Escape");
  await dialog(page).waitFor({ state: "hidden" });
  await page.keyboard.press("Alt+t");
  await page.getByRole("button", { name: "Undo" }).focus();
};

const selectTwoTracks = async (page: Page) => {
  for (const track of LIBRARY.slice(0, 2)) {
    await page
      .getByRole("checkbox", { name: `Select ${track.title}`, exact: true })
      .filter({ visible: true })
      .click();
  }
};

/** A row control of the first track, in the table or on its card. */
const rowButton = (page: Page, name: "Rating for" | "More actions for") =>
  page.getByRole("button", { name: `${name} ${LIBRARY[0].title}` });

const openRowMenu =
  (name: "Rating for" | "More actions for") => async (page: Page) => {
    await rowButton(page, name).click();
    await page.getByRole("menu").waitFor();
  };

const pickRowAction = (item: string) => async (page: Page) => {
  await openRowMenu("More actions for")(page);
  await page.getByRole("menuitem", { name: item }).click();
  await dialog(page).waitFor();
};

const hoverRow = async (page: Page) => {
  await rowButton(page, "Rating for").hover();
  await page.getByRole("tooltip").waitFor();
};

const setPreference = async (page: Page) => {
  await openRowMenu("Rating for")(page);
  await page.getByRole("menuitemradio", { name: /^Yah/ }).click();
  await page.getByRole("button", { name: "Undo" }).waitFor();
};

/** Focus a control as the keyboard does, so that its ring shows. */
const focusByKeyboard = async (page: Page, control: Locator) => {
  await page.keyboard.press("Tab");
  await control.focus();
};

const answerSameName = (button: string) => async (page: Page) => {
  await page.getByRole("button", { name: button }).first().click();
  await page.getByRole("button", { name: "Undo" }).waitFor();
};

const openBulkPreference = async (page: Page) => {
  await selectTwoTracks(page);
  await page.getByRole("button", { name: "Set rating" }).click();
  await page.getByRole("menu").waitFor();
};

const openMatching = (page: Page) => page.getByText("Matching details").click();

/** Open one of the repairs, and look for the other song. */
const searchFrom = (repair: RegExp) => async (page: Page) => {
  await openMatching(page);
  await openDialog(repair)(page);
  await page.keyboard.type("elevator");
  await page.getByRole("option").first().waitFor();
};

const nameNewPlaylist = async (page: Page) => {
  await pickRowAction("Add to playlist…")(page);
  await page.keyboard.type("dinner");
  await page.getByRole("option", { name: "New playlist dinner" }).waitFor();
};

const [FIRST_TITLE, , THIRD_TITLE] = LIBRARY.map(({ title }) => title);

/** An icon button of one playlist track, for example `Reorder`. */
export const trackButton = (page: Page, action: string, title: string) =>
  page.getByRole("button", { name: `${action} ${title}`, exact: true });

/** Drag a playlist track over another one, and hold it there. */
export async function holdTrack(page: Page, title: string, over: string) {
  const start = await trackButton(page, "Reorder", title).boundingBox();
  const end = await trackButton(page, "Reorder", over).boundingBox();
  if (!start || !end) throw new Error("The grips are not on the page");
  const x = start.x + start.width / 2;
  await page.mouse.move(x, start.y + start.height / 2);
  await page.mouse.down();
  await page.mouse.move(x, end.y + end.height / 2, { steps: 8 });
}

const refusePosition = async (page: Page) => {
  await pickRowAction("Move to position…")(page);
  await page.getByRole("textbox", { name: "Position" }).fill("99");
  await page.keyboard.press("Enter");
  await page.getByRole("alert").waitFor();
};

/** A full-page capture resizes the window, which cancels a drag. */
const trackList = (page: Page) => page.getByRole("region", { name: "Tracks" });

/** Drag the first track over the third, and hold it there. */
const holdFirstTrack = async (page: Page) => {
  // On a phone the third track starts under the bottom bar.
  await trackButton(page, "Reorder", THIRD_TITLE).evaluate((grip) =>
    grip.scrollIntoView({ block: "center", behavior: "instant" }),
  );
  await holdTrack(page, FIRST_TITLE, THIRD_TITLE);
};

const holdSelection = async (page: Page) => {
  await selectTwoTracks(page);
  await holdFirstTrack(page);
};

const moveTrackDown = async (page: Page) => {
  await trackButton(page, "Reorder", FIRST_TITLE).focus();
  await page.keyboard.press("Alt+ArrowDown");
  await page.getByRole("button", { name: "Undo" }).waitFor();
};

const editText = (text: string) => async (page: Page) => {
  await page.getByRole("button", { name: text, exact: true }).click();
  await page.getByRole("textbox").waitFor();
};

const saveName = async (page: Page) => {
  await editText(PLAYLISTS[0].name)(page);
  await page.getByRole("textbox").fill("Late Night Drive, Extended");
  await page.keyboard.press("Enter");
};

const refuseName = async (page: Page) => {
  await saveName(page);
  await page.getByRole("alert").waitFor();
};

const sendQuestion = async (page: Page, question: string) => {
  const input = page.getByPlaceholder("Ask about your music…");
  await input.fill(question);
  await input.press("Enter");
  await page.getByText(question).last().waitFor();
};

/** Do `act`, then stop the reply that it leaves open. */
const thenStop =
  (act: (page: Page) => Promise<unknown>) => async (page: Page) => {
    await act(page);
    await page.getByRole("button", { name: "Stop generating" }).click();
  };

/** Ask each question, then press the button, and wait for every answer. */
const converse =
  (questions: readonly string[], button?: string) => async (page: Page) => {
    const answered = () =>
      page.getByRole("button", { name: "Send message" }).waitFor();
    for (const question of questions) {
      await sendQuestion(page, question);
      await answered();
    }
    if (button) {
      await page.getByRole("button", { name: button }).click();
      await answered();
    }
  };

/** Decide on a proposal that the server then holds. */
const decide = (button: string) => async (page: Page) => {
  await converse([ASK.create])(page);
  await page.getByRole("button", { name: button }).click();
  await page.getByRole("button", { name: "Stop generating" }).waitFor();
};

/**
 * Ask a question whose reply stops half way and stays open. Playwright can only
 * answer a request whole, so the page itself holds this stream.
 */
const getHalfReply = async (page: Page) => {
  await page.evaluate((body) => {
    const original = window.fetch;
    window.fetch = async (input, init) => {
      if (input !== "/api/v1/chat") return original(input, init);
      const held = new ReadableStream({
        start: (stream) => stream.enqueue(new TextEncoder().encode(body)),
      });
      return new Response(held);
    };
  }, HALF_REPLY.body);
  await sendQuestion(page, ASK.lookup);
  await page.getByText("Running code…").waitFor();
};

const exportCard = (page: Page) =>
  page
    .getByText("Spotify Data Export")
    .locator("xpath=ancestor::div[contains(@class,'rounded-xl')][1]");

// ─── Scenarios ───────────────────────────────────────────────────────────────

const SERVER_ERROR = errorRes(400, "BAD_REQUEST", "The request failed");

/** The standard states of a page whose content comes from one endpoint. */
const readStates = (
  page: string,
  path: string,
  endpoint: keyof ApiMocks,
  empty?: ApiMocks,
): Scenario[] => [
  { name: `${page}/full`, path },
  { name: `${page}/loading`, path, mocks: { [endpoint]: pending() } },
  { name: `${page}/error`, path, mocks: { [endpoint]: SERVER_ERROR } },
  ...(empty ? [{ name: `${page}/empty`, path, mocks: empty }] : []),
];

/** One scenario for each entry of a state map; `prefix` ends in `page/`. */
const eachState = (
  prefix: string,
  states: Record<string, ApiMocks>,
  rest: Omit<Scenario, "name" | "mocks">,
): Scenario[] =>
  Object.entries(states).map(([state, mocks]) => ({
    name: `${prefix}${state}`,
    mocks,
    ...rest,
  }));

const TRACK = `/library/${LIBRARY[0].id}`;
const ARTIST = `/artists/${fixtureId("artist", 1)}`;
const ALBUM = `/albums/${albumIdOf("Tidal Rooms")}`;
const PLAYLIST = `/playlists/${fixtureId("playlist", 1)}`;
const REORDER = "PATCH /playlists/{playlist_id}/tracks/reorder";
const WORKFLOW = `/workflows/${WF_A}`;

export const SCENARIOS: Scenario[] = [
  ...readStates("dashboard", "/", "GET /stats/dashboard", emptyDashboard),

  ...readStates("library", "/library", "GET /tracks", {
    "GET /tracks": paged([]),
  }),
  { name: "library/filters-open", path: "/library", act: openFilters },
  { name: "library/outside-library", path: "/library?library=out" },
  {
    name: "library/search-outside-library",
    path: "/library?q=elevator",
    mocks: outsideLibraryMatches,
  },
  { name: "library/row-hover", path: "/library", act: hoverRow },
  {
    name: "library/preference-menu",
    path: "/library",
    act: openRowMenu("Rating for"),
  },
  {
    name: "library/row-menu",
    path: "/library",
    act: openRowMenu("More actions for"),
  },
  { name: "library/two-selected", path: "/library", act: selectTwoTracks },
  {
    name: "library/focus-preference",
    path: "/library",
    act: (page) => focusByKeyboard(page, rowButton(page, "Rating for")),
  },
  {
    name: "library/focus-row-menu",
    path: "/library",
    act: (page) => focusByKeyboard(page, rowButton(page, "More actions for")),
  },
  {
    name: "library/focus-bar",
    path: "/library",
    act: async (page) => {
      await selectTwoTracks(page);
      await focusByKeyboard(
        page,
        page.getByRole("button", { name: "Add tags" }),
      );
    },
  },
  {
    name: "library/two-selected-beside-chat",
    path: "/library",
    widths: DESKTOP,
    act: async (page) => {
      await page.getByRole("button", { name: /assistant/i }).click();
      await page.getByPlaceholder("Ask about your music…").waitFor();
      await selectTwoTracks(page);
    },
  },
  {
    name: "library/two-selected-menu",
    path: "/library",
    act: openBulkPreference,
  },
  {
    name: "library/undo-showing",
    path: "/library",
    mocks: writableLibrary,
    act: setPreference,
  },
  {
    name: "library/dialog-tags",
    path: "/library",
    act: pickRowAction("Edit tags…"),
  },
  {
    name: "library/dialog-playlist",
    path: "/library",
    act: pickRowAction("Add to playlist…"),
  },
  {
    name: "library/dialog-playlist-new",
    path: "/library",
    act: nameNewPlaylist,
    region: dialog,
  },
  {
    name: "library/save-as-workflow",
    path: "/library?preference=star",
    act: openSaveAsWorkflow,
  },
  {
    name: "library/two-tags",
    path: "/library?tag=mood:chill&tag=banger",
    act: (page) =>
      page.getByRole("group", { name: "Tag filter mode" }).waitFor(),
  },

  ...readStates("track-detail", TRACK, "GET /tracks/{track_id}"),
  ...eachState("track-detail/", trackStates, { path: TRACK }),
  { name: "track-detail/matching-open", path: TRACK, act: openMatching },
  {
    name: "track-detail/dialog-move",
    path: TRACK,
    act: searchFrom(/^Move to another song/),
    region: dialog,
  },
  {
    name: "track-detail/dialog-tags",
    path: TRACK,
    act: openDialog("Add tag"),
    region: dialog,
  },
  {
    name: "track-detail/song-playing",
    path: TRACK,
    mocks: playingMocks(),
  },
  {
    name: "track-detail/dialog-merge",
    path: TRACK,
    act: searchFrom(/^Merge with/),
    region: dialog,
  },
  {
    name: "track-detail/dialog-playlist",
    path: TRACK,
    act: openDialog("Add to playlist"),
    region: dialog,
  },

  ...readStates("plays", "/library/plays", "GET /plays", emptyPlays),
  {
    name: "plays/date-range",
    path: "/library/plays?from=2026-08-01T00%3A00%3A00Z&to=2026-08-08T00%3A00%3A00Z",
  },
  {
    name: "plays/more-sheet",
    path: "/library/plays",
    widths: MOBILE_SHELL,
    act: openDialog(/more/i),
  },

  ...readStates("artists", "/artists", "GET /artists", {
    "GET /artists": paged([]),
  }),
  { name: "artists/scope-focused", path: "/artists", act: focusScope },
  {
    name: "artists/same-name",
    path: "/artists?same_name=1&sort=name_asc",
    mocks: { "GET /artists": paged(SAME_NAME_ARTISTS) },
  },
  {
    name: "artists/same-name-empty",
    path: "/artists?same_name=1&sort=name_asc",
    mocks: { "GET /artists": paged([]) },
  },
  {
    name: "artists/search-same-name",
    path: "/artists?q=meridian",
    mocks: {
      "GET /artists": paged(
        SAME_NAME_ARTISTS.filter(({ name }) => name === "Meridian"),
      ),
    },
  },
  ...readStates("artist-detail", ARTIST, "GET /artists/{artist_id}"),
  {
    name: "artist-detail/many-albums",
    path: ARTIST,
    mocks: longDiscography,
  },
  {
    name: "artist-detail/outside-library",
    path: ARTIST,
    mocks: {
      ...outsideLibraryMatches,
      "GET /artists/{artist_id}": json({
        ...ARTIST_DETAIL,
        track_count: 0,
        play_count: 0,
      }),
      "GET /albums": paged([]),
    },
  },
  {
    name: "artist-detail/not-looked-up",
    path: ARTIST,
    mocks: {
      "GET /artists/{artist_id}": json({
        ...ARTIST_DETAIL,
        mbid: null,
        kind: null,
        related: [],
        connector_mappings: ARTIST_DETAIL.connector_mappings?.slice(0, 1),
        details_pending: true,
      }),
    },
  },
  {
    name: "artist-detail/no-albums",
    path: ARTIST,
    mocks: { "GET /albums": paged([]) },
  },

  ...(Object.keys(namesakeStates) as (keyof typeof namesakeStates)[]).map(
    (state) => ({
      name: `artist-detail/${state}`,
      path: ARTIST,
      mocks: namesakePage(state),
    }),
  ),
  ...(
    [
      ["joined", "same-name-one", "Same artist"],
      ["kept-apart", "same-name-four", "Different artists"],
      ["separated", "includes-one", "Separate"],
    ] as const
  ).map(([answer, state, button]) => ({
    name: `artist-detail/undo-${answer}`,
    path: ARTIST,
    mocks: namesakePage(state),
    act: answerSameName(button),
  })),
  {
    name: "artist-detail/same-name-focused",
    path: ARTIST,
    mocks: namesakePage("same-name-four"),
    act: (page) =>
      focusByKeyboard(
        page,
        page.getByRole("button", { name: "Same artist" }).nth(1),
      ),
  },

  ...readStates("albums", "/albums", "GET /albums", {
    "GET /albums": paged([]),
  }),
  { name: "albums/many-pages", path: "/albums?page=2", mocks: manyAlbums },
  { name: "albums/newest", path: "/albums?sort=release_date_desc" },
  { name: "albums/title-desc", path: "/albums?sort=title_desc" },
  { name: "albums/search-none", path: "/albums?q=polka" },
  { name: "albums/search-focused", path: "/albums", act: focusSearch },
  {
    name: "albums/by-artist",
    path: `/albums?artist=${fixtureId("artist", 1)}`,
  },
  {
    name: "albums/by-artist-none",
    path: `/albums?artist=${fixtureId("artist", 1)}`,
    mocks: { "GET /albums": paged([]) },
  },
  {
    name: "albums/sort-menu",
    path: "/albums",
    widths: [390],
    act: openSortMenu,
  },
  {
    name: "albums/more-sheet",
    path: "/albums",
    widths: MOBILE_SHELL,
    act: openDialog(/more/i),
  },

  ...readStates("album-detail", ALBUM, "GET /albums/{album_id}"),
  ...eachState("album-detail/", albumStates, { path: ALBUM }),
  {
    name: "album-detail/not-found",
    path: ALBUM,
    mocks: {
      "GET /albums/{album_id}": errorRes(404, "NOT_FOUND", "No such album"),
    },
  },
  {
    name: "album-detail/row-menu",
    path: ALBUM,
    act: openRowMenu("More actions for"),
  },
  { name: "album-detail/all-selected", path: ALBUM, act: selectWholeAlbum },
  {
    name: "album-detail/undo-showing",
    path: ALBUM,
    mocks: writableAlbum,
    act: setPreference,
  },

  ...readStates("playlists", "/playlists", "GET /playlists", {
    "GET /playlists": paged([]),
  }),
  { name: "playlists/search-results", path: "/playlists?q=ing" },
  { name: "playlists/search-none", path: "/playlists?q=polka" },
  { name: "playlists/search-focused", path: "/playlists", act: focusSearch },
  ...(
    [
      "name_asc",
      "name_desc",
      "track_count_asc",
      "track_count_desc",
      "updated_at_asc",
    ] as const
  ).map((sort) => ({
    name: `playlists/sort-${sort}`,
    path: `/playlists?sort=${sort}`,
  })),
  {
    name: "playlists/sort-menu",
    path: "/playlists",
    widths: [390],
    act: openSortMenu,
  },
  {
    name: "playlists/sync-status-tooltip",
    path: "/playlists",
    act: hoverSyncStatus,
  },
  {
    name: "playlists/import-picker-artwork",
    path: "/playlists",
    mocks: importWithArtwork,
    act: openImport,
    region: dialog,
  },
  { name: "playlists/import-service", path: "/playlists", act: openImportMenu },
  {
    name: "playlists/import-confirm-pull-only",
    path: "/playlists",
    act: confirmAppleImport,
    region: dialog,
  },
  {
    name: "playlists/import-picker",
    path: "/playlists",
    act: openImport,
    region: dialog,
  },
  {
    name: "playlists/import-picker-no-access",
    path: "/playlists",
    mocks: lostAccessImport,
    act: selectEveryImport,
    region: dialog,
  },
  {
    name: "playlists/import-picker-no-access-menu",
    path: "/playlists",
    mocks: lostAccessImport,
    act: openLostPlaylistMenu,
    region: dialog,
  },
  {
    name: "playlists/import-picker-row-menu",
    path: "/playlists",
    mocks: taggedImport,
    act: (page) => openImportRowMenu(page, /^More actions/),
  },
  {
    name: "playlists/undo-showing",
    path: "/playlists",
    mocks: taggedImport,
    act: removeTagRule,
  },
  {
    name: "playlists/undo-focused",
    path: "/playlists",
    mocks: taggedImport,
    act: focusUndo,
  },
  {
    name: "playlists/create",
    path: "/playlists",
    act: openDialog("New Playlist"),
    region: dialog,
  },

  ...readStates("playlist-detail", PLAYLIST, "GET /playlists/{playlist_id}"),
  ...eachState("playlist-detail/", pageStates, { path: PLAYLIST }),
  ...eachState("playlist-detail/links-", linkStates, { path: PLAYLIST }),
  {
    name: "playlist-detail/row-menu",
    path: PLAYLIST,
    act: openRowMenu("More actions for"),
  },
  {
    name: "playlist-detail/position",
    path: PLAYLIST,
    act: pickRowAction("Move to position…"),
  },
  {
    name: "playlist-detail/position-refused",
    path: PLAYLIST,
    act: refusePosition,
    region: dialog,
  },
  { name: "playlist-detail/selected", path: PLAYLIST, act: selectTwoTracks },
  {
    name: "playlist-detail/dragging",
    path: PLAYLIST,
    act: holdFirstTrack,
    region: trackList,
  },
  {
    name: "playlist-detail/dragging-several",
    path: PLAYLIST,
    act: holdSelection,
    region: trackList,
  },
  {
    name: "playlist-detail/undo-showing",
    path: PLAYLIST,
    mocks: { [REORDER]: pending() },
    act: moveTrackDown,
  },
  {
    name: "playlist-detail/name-hover",
    path: PLAYLIST,
    act: (page) =>
      page
        .getByRole("button", { name: PLAYLISTS[0].name, exact: true })
        .hover(),
  },
  {
    name: "playlist-detail/name-editing",
    path: PLAYLIST,
    act: editText(PLAYLISTS[0].name),
  },
  {
    name: "playlist-detail/name-saving",
    path: PLAYLIST,
    mocks: { "PATCH /playlists/{playlist_id}": pending() },
    act: saveName,
  },
  {
    name: "playlist-detail/long-name-editing",
    path: PLAYLIST,
    mocks: pageStates["long-name"],
    act: editText(LONG_NAME),
  },
  {
    name: "playlist-detail/description-editing",
    path: PLAYLIST,
    act: editText(PLAYLISTS[0].description ?? ""),
  },
  {
    name: "playlist-detail/name-refused",
    path: PLAYLIST,
    mocks: { "PATCH /playlists/{playlist_id}": SERVER_ERROR },
    act: refuseName,
  },
  {
    name: "playlist-detail/dialog-delete",
    path: PLAYLIST,
    act: openDialog("Delete"),
    region: dialog,
  },
  {
    name: "playlist-detail/dialog-link",
    path: PLAYLIST,
    act: openDialog("Link Playlist"),
    region: dialog,
  },
  {
    name: "playlist-detail/dialog-link-pull-only",
    path: PLAYLIST,
    act: linkApple,
    region: dialog,
  },
  ...eachState("playlist-detail/sync-", syncDialogStates, {
    path: PLAYLIST,
    act: openDialog(/^sync/i),
    region: dialog,
  }),

  ...readStates("workflows", "/workflows", "GET /workflows", {
    "GET /workflows": paged([]),
  }),
  {
    name: "workflows/templates",
    path: "/workflows",
    act: openDialog("From template"),
    region: dialog,
  },
  {
    name: "workflows/template-service",
    path: "/workflows",
    act: useTemplate,
  },
  ...readStates("workflow-detail", WORKFLOW, "GET /workflows/{workflow_id}"),
  { name: "workflow-editor/full", path: `${WORKFLOW}/edit` },
  ...Object.entries({
    "step-playlist": openStep,
    "step-playlist-list": browseForStep,
    "step-playlist-picked": pickForStep,
  }).map(([state, act]) => ({
    name: `workflow-editor/${state}`,
    path: `${WORKFLOW}/edit`,
    widths: DESKTOP,
    mocks: appleStep,
    act,
  })),
  {
    name: "workflow-editor/step-public",
    path: `${WORKFLOW}/edit`,
    widths: DESKTOP,
    mocks: publicStep,
    act: openPublicStep,
  },
  ...readStates(
    "workflow-run",
    `${WORKFLOW}/runs/${RUN_ID}`,
    "GET /workflows/{workflow_id}/runs/{run_id}",
  ),
  {
    name: "workflow-run/playlist-changes",
    path: `${WORKFLOW}/runs/${RUN_ID}`,
    act: openPlaylistChanges,
  },
  {
    name: "workflow-run/many-metrics",
    path: `${WORKFLOW}/runs/${RUN_ID}`,
    mocks: {
      "GET /workflows/{workflow_id}/runs/{run_id}": json(manyMetricsRun),
    },
  },

  ...readStates(
    "settings-integrations",
    "/settings/integrations",
    "GET /connectors",
  ),
  { name: "settings-assistant/full", path: "/settings/assistant" },
  { name: "settings-sync/full", path: "/settings/sync" },
  { name: "settings-sync/no-rules", path: "/settings/sync", mocks: noRules },
  {
    name: "settings-sync/rule-playlists",
    path: "/settings/sync",
    act: pickRulePlaylists,
    region: dialog,
  },
  {
    name: "settings-sync/rule-rating",
    path: "/settings/sync",
    act: chooseRuleRating,
    region: dialog,
  },
  {
    name: "settings-sync/export-both",
    path: "/settings/sync",
    act: askBeforeExport,
    region: dialog,
  },
  {
    name: "settings-sync/export-schedule",
    path: "/settings/sync",
    act: scheduleExport,
    region: dialog,
  },
  {
    name: "settings-sync/export-not-counted",
    path: "/settings/sync",
    mocks: noCounts,
  },
  {
    name: "settings-sync/rule-replaced",
    path: "/settings/sync",
    mocks: replacedRules,
    act: replaceRule,
    region: dialog,
  },
  ...eachState("settings-sync/queue-", queueStates, {
    path: "/settings/sync",
    region: exportCard,
  }),
  ...readStates("settings-tags", "/settings/tags", "GET /tags", {
    "GET /tags": json([]),
  }),
  { name: "settings-tags/tooltip", path: "/settings/tags", act: hoverRename },
  ...readStates(
    "settings-activity",
    "/settings/activity",
    "GET /operation-runs",
    {
      "GET /operation-runs": json({ data: [], limit: 20, next_cursor: null }),
    },
  ),
  {
    name: "settings-activity/run-open",
    path: `/settings/activity?run=${PARTIAL_RUN_ID}`,
  },
  {
    name: "settings-activity/running",
    path: "/settings/activity",
    mocks: runningActivity,
  },

  { name: "chat/empty", path: "/chat" },
  {
    name: "chat/now-playing",
    path: "/chat",
    mocks: playingMocks(),
    widths: MOBILE_SHELL,
  },
  {
    name: "now-playing/song",
    path: "/library",
    region: playerBar,
    mocks: playingMocks(),
  },
  {
    name: "now-playing/folded",
    path: "/library",
    region: playerBar,
    mocks: playingMocks(),
    act: (page) =>
      page.getByRole("button", { name: "Fold the player" }).click(),
  },
  {
    name: "now-playing/podcast",
    path: "/library",
    region: playerBar,
    mocks: playingMocks(NOW_PLAYING.podcast),
  },
  {
    name: "now-playing/scope-missing",
    path: "/library",
    region: playerBar,
    mocks: playingMocks(NOW_PLAYING.scopeMissing),
  },
  {
    name: "now-playing/preference-open",
    path: "/chat",
    mocks: playingMocks(),
    act: async (page) => {
      await page.getByRole("button", { name: /^Rating for/ }).click();
      await page.getByRole("menu").waitFor();
    },
    widths: MOBILE_SHELL,
  },
  {
    name: "now-playing/tags-open",
    path: "/chat",
    mocks: playingMocks(),
    act: openDialog(/^3 tags for/),
    widths: MOBILE_SHELL,
  },
  {
    name: "now-playing/editor",
    path: `${WORKFLOW}/edit`,
    mocks: playingMocks(),
    widths: DESKTOP,
  },
  {
    name: "now-playing/beside-chat",
    path: "/library",
    region: playerBar,
    mocks: playingMocks(),
    act: (page) =>
      page.getByRole("button", { name: "Open chat assistant" }).click(),
    widths: DESKTOP,
  },
  {
    name: "chat/conversation",
    path: "/chat",
    act: converse([ASK.lookup, ASK.create]),
  },
  {
    name: "chat/thinking",
    path: "/chat",
    mocks: chatStates.thinking,
    act: (page) => sendQuestion(page, ASK.lookup),
  },
  {
    name: "chat/streaming",
    path: "/chat",
    act: getHalfReply,
  },
  {
    name: "chat/stopped",
    path: "/chat",
    act: thenStop(getHalfReply),
  },
  {
    name: "chat/stopped-before-text",
    path: "/chat",
    mocks: chatStates.thinking,
    act: thenStop((page) => sendQuestion(page, ASK.lookup)),
  },
  {
    name: "chat/long",
    path: "/chat",
    act: converse(longTalk(23)),
  },
  {
    name: "chat/error",
    path: "/chat",
    mocks: chatStates.error,
    act: converse([ASK.lookup]),
  },
  {
    name: "chat/full",
    path: "/chat",
    act: async (page) => {
      await converse(longTalk(24))(page);
      await page
        .getByPlaceholder("Ask about your music…")
        .fill("One more question");
    },
  },
  { name: "chat/wide-table", path: "/chat", act: converse([ASK.wide]) },
  { name: "chat/merge", path: "/chat", act: converse([ASK.merge]) },
  { name: "chat/destructive", path: "/chat", act: converse([ASK.remove]) },
  {
    name: "chat/confirmed",
    path: "/chat",
    act: converse([ASK.create], "Create playlist"),
  },
  {
    name: "chat/cancelled",
    path: "/chat",
    act: converse([ASK.create], "Cancel"),
  },
  {
    name: "chat/confirming",
    path: "/chat",
    mocks: chatStates.confirmationHeld,
    act: decide("Create playlist"),
  },
  {
    name: "chat/cancelling",
    path: "/chat",
    mocks: chatStates.confirmationHeld,
    act: decide("Cancel"),
  },
  {
    name: "chat/confirm-stopped",
    path: "/chat",
    mocks: chatStates.confirmationHeld,
    act: thenStop(decide("Create playlist")),
  },
  {
    name: "chat/confirm-expired",
    path: "/chat",
    mocks: chatStates.confirmationExpired,
    act: converse([ASK.create], "Create playlist"),
  },
  {
    name: "chat/confirm-failed",
    path: "/chat",
    mocks: chatStates.confirmationFailed,
    act: converse([ASK.create], "Create playlist"),
  },
  { name: "chat/draft", path: "/chat", act: converse([ASK.draft]) },
  {
    name: "chat/draft-graph",
    path: "/chat",
    act: async (page) => {
      await converse([ASK.draft])(page);
      await openDialog("View graph")(page);
    },
  },
  {
    name: "chat/draft-saved",
    path: "/chat",
    act: converse([ASK.draft], "Save workflow"),
  },
  {
    name: "chat/import-running",
    path: "/chat",
    act: converse([ASK.sync], "Start import"),
  },
];
