import { Slot } from "radix-ui";
import type { ReactElement } from "react";

import type { ConnectorMetadataSchema } from "#/api/generated/model";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "#/components/ui/dropdown-menu";
import { ConnectorIcon } from "./ConnectorIcon";

interface ServiceMenuProps {
  /** The services that can do it, from `useServicesWith`. */
  services: readonly ConnectorMetadataSchema[];
  /** Says what a choice does. The default is the service's name. */
  describe?: (service: string) => string;
  /** Gets null when no service can do it. */
  onPick: (service: ConnectorMetadataSchema | null) => void;
  /** The button that starts the action. */
  children: ReactElement;
}

/** Asks which service an action is for, but only where there is a choice. */
export function ServiceMenu({
  services,
  describe = (service) => service,
  onPick,
  children,
}: ServiceMenuProps) {
  if (services.length < 2) {
    return (
      <Slot.Root onClick={() => onPick(services[0] ?? null)}>
        {children}
      </Slot.Root>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>{children}</DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {services.map((service) => (
          <DropdownMenuItem key={service.name} onSelect={() => onPick(service)}>
            <ConnectorIcon name={service.name} labelHidden />
            {describe(service.display_name)}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
