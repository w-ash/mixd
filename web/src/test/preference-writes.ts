import { type HttpHandler, HttpResponse, http } from "msw";

import type { PreferenceChangeSchema } from "#/api/generated/model/preferenceChangeSchema";

/** The endpoint that sets preferences, which hands each request to `save`. */
export const preferenceWrites = (
  save: (changes: PreferenceChangeSchema[]) => void,
): HttpHandler =>
  http.post("*/api/v1/tracks/preferences/batch", async ({ request }) => {
    const { changes } = (await request.json()) as {
      changes: PreferenceChangeSchema[];
    };
    save(changes);
    return HttpResponse.json({ changed: changes.length, tracks: [] });
  });
