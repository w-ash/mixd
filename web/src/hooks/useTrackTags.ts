import type { LibraryTrackSchema } from "#/api/generated/model";
import {
  addTrackTagApiV1TracksTrackIdTagsPost,
  deleteTrackTagApiV1TracksTrackIdTagsTagDelete,
} from "#/api/generated/tracks/tracks";
import { useTrackWrite } from "#/hooks/useTrackWrite";
import { useUndoToast } from "#/hooks/useUndoToast";

type TaggedTrack = Pick<LibraryTrackSchema, "id" | "title">;
type Tags = Pick<LibraryTrackSchema, "tags">;

const adding = (id: string, tag: string) => {
  // The server has the last word on spelling; its answer replaces this.
  const shown = tag.toLowerCase();
  return {
    changes: new Map([
      [id, ({ tags = [] }: Tags) => ({ tags: [...new Set([...tags, shown])] })],
    ]),
    send: () => addTrackTagApiV1TracksTrackIdTagsPost(id, { tag }),
  };
};

const removing = (id: string, tag: string) => ({
  changes: new Map([
    [id, ({ tags = [] }: Tags) => ({ tags: tags.filter((t) => t !== tag) })],
  ]),
  send: () => deleteTrackTagApiV1TracksTrackIdTagsTagDelete(id, tag),
});

/**
 * Add and remove the tags of a track, on every page that shows it. Each change
 * that the server makes offers an Undo.
 */
export function useTrackTags() {
  const write = useTrackWrite();
  const undoToast = useUndoToast();

  /** Say that a tag is on the track now, and offer to take it off. */
  const offerUndoOfAdd = ({ id, title }: TaggedTrack, tag: string) =>
    undoToast.show({
      message: `Added ${tag} to ${title}`,
      undo: () => write(removing(id, tag)),
    });

  const addTag = (track: TaggedTrack, rawTag: string) =>
    void write({
      ...adding(track.id, rawTag),
      errorLabel: "Failed to add tag",
      onSaved: ({ status, data }) => {
        if (status === 201 && data.changed) offerUndoOfAdd(track, data.tag);
      },
    });

  const removeTag = ({ id, title }: TaggedTrack, tag: string) =>
    void write({
      ...removing(id, tag),
      errorLabel: "Failed to remove tag",
      onSaved: () =>
        undoToast.show({
          message: `Removed ${tag} from ${title}`,
          undo: () => write(adding(id, tag)),
        }),
    });

  return { addTag, removeTag, offerUndoOfAdd };
}
