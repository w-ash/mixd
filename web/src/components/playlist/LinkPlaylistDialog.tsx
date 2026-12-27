import { Link2, Loader2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { useCreatePlaylistLinkApiV1PlaylistsPlaylistIdLinksPost } from "#/api/generated/playlists/playlists";
import { DirectionChooser } from "#/components/shared/DirectionChooser";
import { ServicePlaylistInput } from "#/components/shared/ServicePlaylistInput";
import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "#/components/ui/select";
import { useServicesWith } from "#/hooks/useConnectors";
import { canPushTo } from "#/lib/connectors";
import type { SyncDirection } from "#/lib/sync-direction";
import { toasts } from "#/lib/toasts";

export function LinkPlaylistDialog({ playlistId }: { playlistId: string }) {
  const [open, setOpen] = useState(false);
  const [playlistInput, setPlaylistInput] = useState("");
  const [pickedDirection, setPickedDirection] = useState<SyncDirection>("push");
  // `null` until the user picks a service; the first one stands in until then,
  // so no effect has to backfill it once the query lands.
  const [pickedService, setPickedService] = useState<string | null>(null);

  const { services, isLoading, isLoadingError } =
    useServicesWith("playlist_import");
  const service =
    services.find((s) => s.name === pickedService) ?? services.at(0);
  const canPush = canPushTo(service);
  const direction = canPush ? pickedDirection : "pull";

  const createLink = useCreatePlaylistLinkApiV1PlaylistsPlaylistIdLinksPost({
    mutation: {
      onSuccess: () => {
        setOpen(false);
        setPlaylistInput("");
        toasts.success("Playlist linked");
      },
      meta: { errorLabel: "Failed to link playlist" },
    },
  });

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!service || !playlistInput.trim()) return;
    createLink.mutate({
      playlistId,
      data: {
        connector: service.name,
        connector_playlist_identifier: playlistInput.trim(),
        sync_direction: direction,
      },
    });
  }

  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={(isOpen) => {
        setOpen(isOpen);
        if (isOpen) {
          setPlaylistInput("");
          setPickedService(null);
          setPickedDirection("push");
        }
      }}
      trigger={
        <Button variant="outline" size="sm">
          <Link2 className="mr-1.5 size-3.5" />
          Link Playlist
        </Button>
      }
    >
      <form onSubmit={handleSubmit}>
        <DialogHeader>
          <DialogTitle>Link External Playlist</DialogTitle>
          <DialogDescription>
            Connect this playlist to an external service for syncing.
          </DialogDescription>
        </DialogHeader>

        {service ? (
          <div className="mt-4 space-y-4">
            <div className="space-y-2">
              <label
                htmlFor="link-connector"
                className="text-sm font-medium text-text"
              >
                Service
              </label>
              <Select
                value={service.name}
                onValueChange={(next) => {
                  setPickedService(next);
                  // The playlist belongs to the previous service.
                  setPlaylistInput("");
                }}
              >
                <SelectTrigger id="link-connector">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {services.map((s) => (
                    <SelectItem key={s.name} value={s.name}>
                      {s.display_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <label
                htmlFor="link-playlist-id"
                className="text-sm font-medium text-text"
              >
                Playlist
              </label>
              <ServicePlaylistInput
                id="link-playlist-id"
                service={service}
                value={playlistInput}
                onChange={setPlaylistInput}
                onlyAddable={direction === "push"}
                placeholder={`Paste ${service.display_name} URL or playlist ID`}
                required
              />
              <p className="text-xs text-text-muted font-body">
                Or paste a playlist URL, URI, or raw ID. The playlist will be
                validated immediately.
              </p>
            </div>
            <DirectionChooser
              value={direction}
              onChange={setPickedDirection}
              connectorLabel={service.display_name}
              canPush={canPush}
              legend="Sync Direction"
            />
          </div>
        ) : (
          <p className="mt-4 font-body text-sm text-text-muted">
            {isLoading ? (
              "Loading your services…"
            ) : isLoadingError ? (
              "Couldn't load your services. Please reload the page."
            ) : (
              <>
                No connected service has playlists. Connect one in{" "}
                <Link
                  to="/settings/integrations"
                  className="underline underline-offset-2 hover:text-primary"
                >
                  Settings
                </Link>
                .
              </>
            )}
          </p>
        )}

        <DialogFooter className="mt-6">
          <Button
            type="button"
            variant="outline"
            onClick={() => setOpen(false)}
          >
            Cancel
          </Button>
          <Button
            type="submit"
            disabled={!service || !playlistInput.trim() || createLink.isPending}
          >
            {createLink.isPending ? (
              <>
                <Loader2 className="mr-1.5 size-3.5 animate-spin" />
                Validating...
              </>
            ) : (
              "Link"
            )}
          </Button>
        </DialogFooter>
      </form>
    </ResponsiveDialog>
  );
}
