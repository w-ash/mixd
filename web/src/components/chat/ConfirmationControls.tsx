import { Check, Loader2, X } from "lucide-react";
import { type ReactNode, useLayoutEffect, useRef } from "react";
import { Link } from "react-router";

import { ChatNotice } from "#/components/chat/ChatNotice";
import { Button } from "#/components/ui/button";
import {
  type ConfirmationState,
  isInFlight,
  selectCanDecide,
  useChatStore,
} from "#/stores/chat-store";

/** Where the effect of a tool shows, for a user who has to look. */
const PLACES = {
  library: { to: "/library", name: "your library" },
  artists: { to: "/artists", name: "your artists" },
  playlists: { to: "/playlists", name: "your playlists" },
  workflows: { to: "/workflows", name: "your workflows" },
  tags: { to: "/settings/tags", name: "your tags" },
  activity: { to: "/settings/activity", name: "your activity" },
} as const;

const PLACE_BY_TOOL: Record<string, keyof typeof PLACES> = {
  manage_playlist: "playlists",
  manage_playlist_entries: "playlists",
  manage_connector_playlist: "playlists",
  manage_playlist_link: "playlists",
  manage_playlist_assignments: "playlists",
  save_workflow: "workflows",
  manage_workflow: "workflows",
  manage_schedule: "workflows",
  run_workflow: "workflows",
  manage_tags: "tags",
  favorite_artist: "artists",
  import_connector_playlists: "activity",
  apply_playlist_assignments: "activity",
  sync_playlist_link: "activity",
  import_data: "activity",
  rebuild_play_history: "activity",
  enrich_artists: "activity",
  enrich_albums: "activity",
  mint_artists: "activity",
};

/** The words for each step, from the button to its outcome. */
export interface ConfirmationWords {
  confirm: string;
  confirming: string;
  confirmed: string;
  cancel: string;
  cancelling: string;
  cancelled: string;
}

function Status({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return (
    <span className="inline-flex h-8 items-center gap-1.5 font-display text-xs font-medium text-text [&_svg]:size-3.5">
      {icon}
      {children}
    </span>
  );
}

/**
 * The decision on a proposed action, and what became of it. The user decides
 * here for every card that proposes one.
 */
export function ConfirmationControls({
  state,
  toolName,
  words,
  isDestructive = false,
  onConfirm,
  onCancel,
}: {
  state: ConfirmationState;
  toolName: string;
  words: ConfirmationWords;
  isDestructive?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const canDecide = useChatStore(selectCanDecide);
  const outcomeRef = useRef<HTMLDivElement>(null);
  const isDeciding = useRef(false);

  // The buttons go when the user decides, so the focus moves to the status that
  // replaces them. Otherwise it falls back to the top of the page.
  useLayoutEffect(() => {
    if (!isDeciding.current || !isInFlight(state)) return;
    isDeciding.current = false;
    outcomeRef.current?.focus({ preventScroll: true });
  }, [state]);
  const decide = (send: () => void) => () => {
    isDeciding.current = true;
    send();
  };

  const place = PLACES[PLACE_BY_TOOL[toolName] ?? "library"];
  const placeLink = (
    <Link to={place.to} className="text-text underline underline-offset-2">
      {place.name}
    </Link>
  );

  const spinner = <Loader2 className="animate-spin text-text-muted" />;
  const cross = <X className="text-text-muted" />;

  const confirming = <Status icon={spinner}>{words.confirming}</Status>;

  const content: Record<ConfirmationState, ReactNode> = {
    pending: (
      <div className="action-row">
        <Button
          size="sm"
          variant={isDestructive ? "destructive" : "default"}
          disabled={!canDecide}
          onClick={decide(onConfirm)}
        >
          {words.confirm}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!canDecide}
          onClick={decide(onCancel)}
        >
          {words.cancel}
        </Button>
      </div>
    ),
    confirming,
    reconfirming: confirming,
    cancelling: <Status icon={spinner}>{words.cancelling}</Status>,
    confirmed: (
      <Status icon={<Check className="text-status-success" />}>
        {words.confirmed}
      </Status>
    ),
    cancelled: <Status icon={cross}>{words.cancelled}</Status>,
    failed: <Status icon={<X className="text-status-error" />}>Failed</Status>,
    // No Cancel here: the action may be done, and a cancel can't undo it.
    unanswered: (
      <>
        <ChatNotice>
          No answer came back, so this may already have run. Check {placeLink}{" "}
          before you try again. It never runs twice.
        </ChatNotice>
        <div className="action-row mt-3">
          <Button
            size="sm"
            variant="outline"
            disabled={!canDecide}
            onClick={decide(onConfirm)}
          >
            Try again
          </Button>
        </div>
      </>
    ),
    expired: (
      <ChatNotice>
        This is no longer waiting for an answer, and nothing ran. Ask for it
        again if you still want it.
      </ChatNotice>
    ),
    unknown: (
      <ChatNotice>
        This can't be sent again: mixd already acted on it, or it expired. Check{" "}
        {placeLink} before you ask for it again.
      </ChatNotice>
    ),
  };

  return (
    <div
      ref={outcomeRef}
      tabIndex={-1}
      aria-live="polite"
      className="mt-4 grow outline-none"
    >
      {content[state]}
    </div>
  );
}
