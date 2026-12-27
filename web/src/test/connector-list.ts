import { HttpResponse, http } from "msw";

import type { ConnectorMetadataSchema } from "#/api/generated/model";
import { makeConnectorMetadata } from "./factories";
import { server } from "./setup";

/** Spotify and Apple Music, both signed in. */
export const SPOTIFY = makeConnectorMetadata({
  name: "spotify",
  status: "connected",
});
export const APPLE = makeConnectorMetadata({
  name: "apple",
  status: "connected",
});

/** The connectors that the API lists. */
export function serveConnectors(...connectors: ConnectorMetadataSchema[]) {
  server.use(
    http.get("*/api/v1/connectors", () => HttpResponse.json(connectors)),
  );
}
