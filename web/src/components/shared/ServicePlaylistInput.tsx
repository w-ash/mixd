import { ListMusic } from "lucide-react";
import { type ComponentProps, useState } from "react";

import { useListConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet } from "#/api/generated/connectors/connectors";
import type { ConnectorMetadataSchema } from "#/api/generated/model";
import { Button } from "#/components/ui/button";
import { Input } from "#/components/ui/input";

import { ConnectorPlaylistPickerDialog } from "./ConnectorPlaylistPickerDialog";

interface ServicePlaylistInputProps
  extends Omit<ComponentProps<typeof Input>, "value" | "onChange"> {
  /** A service that declares `playlist_import`. */
  service: ConnectorMetadataSchema;
  /** The playlist's id on the service, or what the user pasted. */
  value: string;
  onChange: (value: string) => void;
  /** Offer only the playlists that can take new songs. */
  onlyAddable?: boolean;
}

/**
 * One playlist on a service: picked from the service's list, or pasted as a link
 * or an id. The button names the playlist, because an id says nothing to a reader.
 */
export function ServicePlaylistInput({
  service,
  value,
  onChange,
  onlyAddable,
  ...inputProps
}: ServicePlaylistInputProps) {
  const [pickerOpen, setPickerOpen] = useState(false);

  // A pick is named from the list that the picker loaded. Only a playlist that was
  // set before needs a request, and the picker's Refresh renews both.
  const [wasSet] = useState(value !== "");
  const { data } = useListConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet(
    service.name,
    { force_refresh: false },
    {
      query: {
        enabled: wasSet && value !== "",
        staleTime: Number.POSITIVE_INFINITY,
      },
    },
  );
  const picked =
    data?.status === 200
      ? data.data.data.find((p) => p.connector_playlist_identifier === value)
      : undefined;

  return (
    <div className="space-y-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="w-full justify-start"
        onClick={() => setPickerOpen(true)}
      >
        <ListMusic className="size-3.5" />
        <span className="truncate leading-normal">
          {picked
            ? `Selected: ${picked.name}`
            : `Browse ${service.display_name} playlists`}
        </span>
      </Button>
      <Input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        {...inputProps}
      />
      <ConnectorPlaylistPickerDialog
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        connector={service}
        mode="select"
        onlyAddable={onlyAddable}
        onConfirm={([playlist]) => onChange(playlist.id)}
      />
    </div>
  );
}
