import { Monitor, Moon, Sun } from "lucide-react";

import { IconButton } from "#/components/ui/icon-button";
import { useTheme } from "#/contexts/ThemeContext";

const modes = ["dark", "light", "system"] as const;

const modeConfig = {
  dark: { Icon: Moon, label: "Switch to light mode" },
  light: { Icon: Sun, label: "Switch to system theme" },
  system: { Icon: Monitor, label: "Switch to dark mode" },
} as const;

export function ThemeToggle() {
  const { mode, setMode } = useTheme();
  const { Icon, label } = modeConfig[mode];

  function cycle() {
    const next = modes[(modes.indexOf(mode) + 1) % modes.length];
    setMode(next);
  }

  return (
    <IconButton
      label={label}
      size="icon-xs"
      onClick={cycle}
      className="text-text-faint hover:text-text"
    >
      <Icon />
    </IconButton>
  );
}
