import { ListMusic } from "lucide-react";
import { type ComponentProps, useState } from "react";

import { useListConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet } from "#/api/generated/connectors/connectors";
import type { ConnectorMetadataSchema } from "#/api/generated/model";
import { Button } from "#/components/ui/button";
import { Input } from "#/components/ui/input";
import { cn } from "#/lib/utils";

import { ConnectorPlaylistPickerDialog } from "./ConnectorPlaylistPickerDialog";

interface ServicePlaylistInputProps
  extends Omit<ComponentProps<typeof Input>, "value" | "onChange"> {
  /** A service that declares `playlist_import`. */
  service: ConnectorMetadataSchema;
  /** The playlist's id on the service, or what the user pasted. */
  value: string;
  onChange: (value: string) => void;
}

/**
 * One playlist on a service: picked from the service's list, or pasted as a link
 * or an id. The button names the playlist, because an id says nothing to a reader.
 */
export function ServicePlaylistInput({
  service,
  value,
  onChange,
  className,
  ...inputProps
}: ServicePlaylistInputProps) {
  const [pickerOpen, setPickerOpen] = useState(false);

  // The picker's own query, so a pick is named without a request.
  const { data } = useListConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet(
    service.name,
    { force_refresh: false },
    { query: { enabled: value !== "" } },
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
        className={cn("w-full justify-start", className)}
        onClick={() => setPickerOpen(true)}
      >
        <ListMusic className="size-3.5" />
        <span className="truncate">
          {picked
            ? `Selected: ${picked.name}`
            : `Browse ${service.display_name} playlists`}
        </span>
      </Button>
      <Input
        className={className}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        {...inputProps}
      />
      <ConnectorPlaylistPickerDialog
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        connector={service}
        mode="select"
        onConfirm={([playlist]) => onChange(playlist.id)}
      />
    </div>
  );
}
