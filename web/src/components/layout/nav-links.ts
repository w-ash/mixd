import {
  CircleUser,
  History,
  type LucideIcon,
  Plug,
  RefreshCw,
  Sparkles,
  Tag,
} from "lucide-react";

import { authEnabled } from "#/api/auth";

export interface AppLink {
  to: string;
  label: string;
  Icon: LucideIcon;
  /** Exact-match active state, for a path that is a prefix of its siblings. */
  end?: boolean;
}

/** The settings pages, for the sidebar and the phone menu. */
export const SETTINGS_LINKS: AppLink[] = [
  { to: "/settings/integrations", label: "Integrations", Icon: Plug },
  { to: "/settings/assistant", label: "Assistant", Icon: Sparkles },
  { to: "/settings/sync", label: "Sync", Icon: RefreshCw },
  { to: "/settings/tags", label: "Tags", Icon: Tag },
  { to: "/settings/imports", label: "Import History", Icon: History },
  ...(authEnabled
    ? [{ to: "/settings/account", label: "Account", Icon: CircleUser }]
    : []),
];
