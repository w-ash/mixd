import { useMutation } from "@tanstack/react-query";
import { type ComponentProps, type ReactNode, useId } from "react";

import { Button } from "#/components/ui/button";
import { Input } from "#/components/ui/input";
import { authErrorMessage } from "#/lib/auth-errors";

interface AuthFieldProps extends ComponentProps<typeof Input> {
  name: string;
  label: string;
  /** Sits at the end of the label's line. */
  aside?: ReactNode;
}

/** One labelled input of an `AuthForm`. It must be filled in. */
export function AuthField({ label, aside, ...input }: AuthFieldProps) {
  const id = useId();
  return (
    <div className="space-y-2">
      <div className="flex items-baseline justify-between gap-2">
        <label htmlFor={id} className="font-display text-sm text-text-muted">
          {label}
        </label>
        {aside}
      </div>
      <Input id={id} required className="h-11" {...input} />
    </div>
  );
}

/** A mistake in what the user typed. Its message is shown as it is. */
export class FormMistake extends Error {}

interface AuthFormProps {
  submitLabel: string;
  /**
   * Sends the form. A text that it returns takes the place of the form; without
   * one, the page is about to change.
   */
  onSubmit: (fields: FormData) => Promise<string | undefined>;
  children: ReactNode;
}

/** The frame of the sign-in views: fields, one button, and what went wrong. */
export function AuthForm({ submitLabel, onSubmit, children }: AuthFormProps) {
  const { mutate, data, error, isPending, isSuccess } = useMutation({
    mutationFn: onSubmit,
    // Offline, the call fails and says so. By default it would wait.
    networkMode: "always",
    meta: { suppressErrorToast: true },
  });

  if (data) {
    return (
      <p role="status" className="text-center text-sm text-text">
        {data}
      </p>
    );
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        mutate(new FormData(event.currentTarget));
      }}
    >
      {children}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error instanceof FormMistake
            ? error.message
            : authErrorMessage(error)}
        </p>
      )}
      <Button
        type="submit"
        className="h-11 w-full"
        disabled={isPending || isSuccess}
      >
        {isPending || isSuccess ? "One moment…" : submitLabel}
      </Button>
    </form>
  );
}
