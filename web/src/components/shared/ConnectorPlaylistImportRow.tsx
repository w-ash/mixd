import { MoreHorizontal } from "lucide-react";

import type {
  ActiveAssignmentSchema,
  ConnectorPlaylistBrowseSchema,
} from "#/api/generated/model";
import { Checkbox } from "#/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "#/components/ui/dropdown-menu";
import { IconButton } from "#/components/ui/icon-button";
import { useRemovePlaylistRule } from "#/hooks/useRemovePlaylistRule";
import { getConnectorLabel } from "#/lib/connector-brand";
import { preferenceName } from "#/lib/preferences";
import { cn } from "#/lib/utils";

import { ConnectorPlaylistSummary } from "./ConnectorPlaylistSummary";
import { PreferenceBadge, type PreferenceState } from "./PreferenceToggle";
import { TagChip } from "./TagChip";

interface ConnectorPlaylistImportRowProps {
  playlist: ConnectorPlaylistBrowseSchema;
  /** Connector key — namespaces the checkbox id across mounted pickers. */
  connectorName: string;
  selected: boolean;
  onSelectedChange: (next: boolean) => void;
  /** Opens the dialog for a new rule. Without it the row has no menu, and it says
   * nothing about the import. */
  onAddRule?: (playlist: ConnectorPlaylistBrowseSchema) => void;
}

/**
 * Multi-select row of the connector playlist picker: checkbox, the playlist with
 * what its rules give, and a menu to add or remove a rule.
 *
 * A playlist that Mixd has not seen in the account is listed for its rules, which
 * can only be removed.
 */
export function ConnectorPlaylistImportRow({
  playlist,
  connectorName,
  selected,
  onSelectedChange,
  onAddRule,
}: ConnectorPlaylistImportRowProps) {
  const { remove, confirmation } = useRemovePlaylistRule();
  const removeRule = (rule: ActiveAssignmentSchema) =>
    remove({
      ...rule,
      playlists: [
        {
          assignmentId: rule.assignment_id,
          playlistId: playlist.connector_playlist_db_id,
          name: playlist.name,
          accessible: playlist.accessible,
        },
      ],
    });

  const rowId = `${connectorName}-pick-${playlist.connector_playlist_identifier}`;
  const tagRules = playlist.current_assignments.filter(
    (a) => a.action_type === "add_tag",
  );
  const ratingRule = playlist.current_assignments.find(
    (a) => a.action_type === "set_preference",
  );
  const hasRules = playlist.current_assignments.length > 0;

  return (
    <div className="flex items-center gap-3 border-b px-3 py-2 last:border-b-0 hover:bg-accent/30">
      <Checkbox
        id={rowId}
        checked={selected}
        disabled={!playlist.accessible}
        onCheckedChange={(next) => onSelectedChange(next === true)}
        className="mobile-tap-area"
      />
      <label
        htmlFor={rowId}
        className={cn(
          "min-w-0 flex-1",
          playlist.accessible && "cursor-pointer",
        )}
      >
        <ConnectorPlaylistSummary
          playlist={playlist}
          hideImportStatus={!onAddRule}
          badges={
            <>
              {ratingRule && (
                <PreferenceBadge
                  state={ratingRule.action_value as PreferenceState}
                />
              )}
              {tagRules.map((a) => (
                <TagChip
                  key={a.assignment_id}
                  tag={a.action_value}
                  className="text-xs"
                />
              ))}
            </>
          }
        />
      </label>
      {onAddRule && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <IconButton label={`More actions for ${playlist.name}`} size="icon">
              <MoreHorizontal />
            </IconButton>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="max-w-72">
            {playlist.open_url && (
              <DropdownMenuItem asChild>
                <a
                  href={playlist.open_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Open in {getConnectorLabel(connectorName)}
                </a>
              </DropdownMenuItem>
            )}
            {!playlist.open_url && playlist.open_hint && (
              <p className="px-2 py-1.5 text-sm text-text-muted">
                {playlist.open_hint}
              </p>
            )}
            {playlist.accessible && (
              <>
                <DropdownMenuItem onSelect={() => onAddRule(playlist)}>
                  Add a rule…
                </DropdownMenuItem>
                {hasRules && <DropdownMenuSeparator />}
              </>
            )}
            {tagRules.map((a) => (
              <DropdownMenuItem
                key={`remove-${a.assignment_id}`}
                variant="destructive"
                onSelect={() => removeRule(a)}
              >
                Remove rule: {a.action_value}
              </DropdownMenuItem>
            ))}
            {ratingRule && (
              <DropdownMenuItem
                variant="destructive"
                onSelect={() => removeRule(ratingRule)}
              >
                Remove rule: {preferenceName(ratingRule.action_value)}
              </DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      {confirmation}
    </div>
  );
}
