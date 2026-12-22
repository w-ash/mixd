import type { PlaylistDetailSchema } from "#/api/generated/model";
import {
  getGetPlaylistApiV1PlaylistsPlaylistIdGetQueryKey,
  getListPlaylistsApiV1PlaylistsGetQueryKey,
  updatePlaylistApiV1PlaylistsPlaylistIdPatch,
} from "#/api/generated/playlists/playlists";
import { InlineTextEdit } from "#/components/shared/InlineTextEdit";
import { useOptimisticWrite } from "#/hooks/useOptimisticWrite";
import { useUndoToast } from "#/hooks/useUndoToast";
import { decodeHtmlEntities } from "#/lib/format";

/** Without params, the list key is the prefix of every cached page. */
const PLAYLIST_COPIES = {
  listKey: getListPlaylistsApiV1PlaylistsGetQueryKey(),
  detailKey: getGetPlaylistApiV1PlaylistsPlaylistIdGetQueryKey,
};

const FIELDS = {
  name: {
    label: "Playlist name",
    changed: "Name changed",
    validate: (text: string) => (text ? undefined : "A playlist needs a name."),
  },
  description: {
    label: "Playlist description",
    changed: "Description changed",
    placeholder: "Add a description",
  },
};

interface PlaylistTextProps {
  playlist: PlaylistDetailSchema;
  field: keyof typeof FIELDS;
}

/** The name or the description of a playlist, edited in place. */
export function PlaylistText({ playlist, field }: PlaylistTextProps) {
  const { changed, ...edit } = FIELDS[field];
  const write = useOptimisticWrite<PlaylistDetailSchema>({
    queue: `playlist-text:${playlist.id}`,
    copies: PLAYLIST_COPIES,
    invalidates: ["playlists"],
  });
  const undoToast = useUndoToast();

  // The API reads a missing field as "unchanged", so "" is what clears one.
  const toWrite = (text: string) => ({
    changes: new Map([[playlist.id, () => ({ [field]: text })]]),
    send: () =>
      updatePlaylistApiV1PlaylistsPlaylistIdPatch(playlist.id, {
        [field]: text,
      }),
  });

  const save = async (text: string) => {
    let old = playlist[field] ?? "";
    const saving = write({
      ...toWrite(text),
      onSaved: (_response, before) => {
        old = before.get(playlist.id)?.[field] ?? "";
      },
    });
    // Offered before the answer: a click that leaves the field can make an offer
    // of its own, and this one must not replace it.
    const endOffer = undoToast.show({
      message: changed,
      undo: async () => {
        const isSaved = await saving.then(
          () => true,
          () => false,
        );
        if (isSaved) await write(toWrite(old));
      },
    });
    try {
      await saving;
    } catch (error) {
      endOffer();
      throw error;
    }
  };

  return (
    <InlineTextEdit
      {...edit}
      value={decodeHtmlEntities(playlist[field] ?? "")}
      onSave={save}
    />
  );
}
