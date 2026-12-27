import { useMemo } from "react";

import { useGetConnectorsApiV1ConnectorsGet } from "#/api/generated/connectors/connectors";
import type {
  Capability,
  ConnectorMetadataSchema,
} from "#/api/generated/model";
import { STALE } from "#/api/query-client";
import { isSignedIn } from "#/lib/connectors";

const NO_CONNECTORS: ConnectorMetadataSchema[] = [];

/** Every connector, with the user's sign-in status and what it can do. */
export function useConnectors() {
  const { data, isLoading, isLoadingError, error } =
    useGetConnectorsApiV1ConnectorsGet({ query: { staleTime: STALE.STATIC } });

  return {
    connectors: data?.status === 200 ? data.data : NO_CONNECTORS,
    isLoading,
    isLoadingError,
    error,
  };
}

/** The services that can do this and that the user signed in to. */
export function useServicesWith(capability: Capability) {
  const { connectors, ...query } = useConnectors();
  const services = useMemo(
    () =>
      connectors.filter(
        (c) => isSignedIn(c) && c.capabilities.includes(capability),
      ),
    [connectors, capability],
  );

  return { services, ...query };
}
