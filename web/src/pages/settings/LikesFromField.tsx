import type { LikesFrom } from "#/api/generated/model";
import {
  useGetSettingsApiV1SettingsGet,
  usePatchSettingsApiV1SettingsPatch,
} from "#/api/generated/settings/settings";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { getConnectorLabel } from "#/lib/connector-brand";

const CHOICES = [
  { value: "yah", label: "Yah and Star" },
  { value: "star", label: "Star only" },
] as const satisfies { value: LikesFrom; label: string }[];

/** From which rating mixd likes a song on the service. */
export function LikesFromField({ service }: { service: string }) {
  const { data, isLoadingError } = useGetSettingsApiV1SettingsGet();
  const patch = usePatchSettingsApiV1SettingsPatch({
    mutation: {
      // The choice shows at once, and stays until the saved one is here.
      meta: {
        errorLabel: "Couldn't save the setting",
        awaitInvalidation: true,
      },
    },
  });
  const saved =
    data?.status === 200 ? data.data.likes_from?.[service] : undefined;
  const pending = patch.isPending
    ? patch.variables.data.likes_from?.[service]
    : undefined;
  const value = pending ?? saved;
  if (value === undefined && !isLoadingError) return null;

  const label = getConnectorLabel(service);
  const failure = isLoadingError
    ? "Couldn't load from which rating songs get a like. Reload the page to change it."
    : undefined;
  return (
    <div>
      <SegmentedControl
        label={`Songs to like on ${label}`}
        options={CHOICES}
        value={value}
        onValueChange={(next) =>
          patch.mutate({ data: { likes_from: { [service]: next } } })
        }
        disabledReason={failure}
        size="sm"
        className="flex w-full"
      />
      <p className="mt-2 text-xs text-text-faint">
        {failure ??
          (value === "yah"
            ? `Songs that you rate Yah or Star get a like on ${label}. Rate one lower, and the like goes.`
            : `Only your Stars get a like on ${label}. Rate one lower, and the like goes.`)}
      </p>
    </div>
  );
}
