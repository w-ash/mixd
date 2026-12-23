import {
  Disc3,
  ListMusic,
  Play,
  Settings as SettingsIcon,
  Users,
} from "lucide-react";
import { NavLink } from "react-router";

import { type AppLink, SETTINGS_LINKS } from "#/components/layout/nav-links";
import { ThemeToggle } from "#/components/layout/ThemeToggle";
import { Sheet } from "#/components/ui/sheet";
import { cn } from "#/lib/utils";

const linkClass =
  "flex items-center gap-3 rounded-md px-3 py-3 font-display text-sm transition-colors min-h-[44px]";
const activeClass = "bg-surface text-primary";
const inactiveClass = "text-text hover:bg-surface";

const SHEET_LINKS: readonly AppLink[] = [
  { to: "/library/plays", label: "Plays", Icon: Play },
  { to: "/artists", label: "Artists", Icon: Users },
  { to: "/albums", label: "Albums", Icon: Disc3 },
  { to: "/playlists", label: "Playlists", Icon: ListMusic },
  ...SETTINGS_LINKS,
];

interface MobileMoreSheetProps {
  open: boolean;
  onClose: () => void;
}

export function MobileMoreSheet({ open, onClose }: MobileMoreSheetProps) {
  return (
    <Sheet open={open} onClose={onClose} ariaLabel="More navigation">
      <div className="flex flex-col gap-0.5">
        {SHEET_LINKS.map(({ to, label, Icon }) => (
          <NavLink
            key={to}
            to={to}
            onClick={onClose}
            className={({ isActive }) =>
              cn(linkClass, isActive ? activeClass : inactiveClass)
            }
          >
            <Icon
              strokeWidth={1.5}
              className="size-[18px]"
              aria-hidden="true"
            />
            {label}
          </NavLink>
        ))}
      </div>

      <div className="mt-3 flex items-center justify-between border-t border-border px-3 pt-3">
        <NavLink
          to="/settings"
          onClick={onClose}
          className="font-display text-xs uppercase tracking-wider text-text-faint hover:text-text"
        >
          <span className="inline-flex items-center gap-2">
            <SettingsIcon className="size-3.5" aria-hidden="true" />
            All settings
          </span>
        </NavLink>
        <ThemeToggle />
      </div>
    </Sheet>
  );
}
