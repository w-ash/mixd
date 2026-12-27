import { type ReactNode, useId, useState } from "react";

import { authService, sendConfirmationCode } from "#/api/auth";
import { Button } from "#/components/ui/button";
import { useAuthCall } from "#/hooks/useAuthCall";
import { MAIL_HINT } from "#/lib/auth-mail";

import { AuthError, AuthField, AuthForm, text } from "./AuthForm";

interface ConfirmAddressProps {
  email: string;
  /** Emails a code to the address. */
  sendCode?: (email: string) => Promise<void>;
  /** Checks the code, with what else the form asks for. */
  checkCode?: (
    otp: string,
    fields: FormData,
    signal: AbortSignal,
  ) => Promise<unknown>;
  /** What to expect of the email, besides where it comes from. */
  mailNote?: string;
  /** More fields, below the code. */
  children?: ReactNode;
  /** Goes on after the right code. `signal` ends with this step. */
  onConfirmed: (signal: AbortSignal) => Promise<void>;
  onCancel: () => void;
}

/**
 * Takes the code from the email that shows that an address is the user's own.
 * By default that is the account's address, and the service marks it confirmed.
 */
export function ConfirmAddress({
  email,
  sendCode = sendConfirmationCode,
  checkCode = (otp, _fields, signal) =>
    authService().emailOtp.verifyEmail({
      email,
      otp,
      fetchOptions: { signal },
    }),
  mailNote,
  children,
  onConfirmed,
  onCancel,
}: ConfirmAddressProps) {
  const id = useId();
  const [newCodes, setNewCodes] = useState(0);
  const [isChecking, setIsChecking] = useState(false);
  const { mutate, error, isPending } = useAuthCall(async () => {
    await sendCode(email);
    setNewCodes((count) => count + 1);
  });

  return (
    <div className="space-y-4">
      {/* Read out with the field, which takes the focus with each code. */}
      <p id={id} className="text-sm text-text wrap-anywhere">
        {newCodes > 0
          ? `We sent a new code to ${email}. Only the newest one works, for 5 minutes.`
          : `We sent a code to ${email}. Type it here to confirm that the address is yours. It works for 5 minutes.`}
      </p>
      <p className="text-sm text-text-muted wrap-anywhere">
        {MAIL_HINT} {mailNote}
      </p>
      {/* A new code starts the form anew: what was typed and said is over. */}
      <AuthForm
        key={newCodes}
        submitLabel="Confirm address"
        disabled={isPending}
        onSubmit={async (fields, signal) => {
          const otp = text(fields, "code").replace(/\s/g, "");
          setIsChecking(true);
          try {
            await checkCode(otp, fields, signal);
            await onConfirmed(signal);
          } catch (error) {
            setIsChecking(false);
            throw error;
          }
          return undefined;
        }}
      >
        <AuthField
          label="Code"
          name="code"
          inputMode="numeric"
          autoComplete="one-time-code"
          aria-describedby={id}
          autoFocus
        />
        {children}
      </AuthForm>
      {error && <AuthError error={error} />}
      <div className="flex justify-between gap-2">
        <Button
          variant="ghost"
          disabled={isPending || isChecking}
          onClick={() => mutate()}
        >
          Send a new code
        </Button>
        <Button variant="ghost" disabled={isChecking} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
