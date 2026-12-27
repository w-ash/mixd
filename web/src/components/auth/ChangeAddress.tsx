import { useRef, useState } from "react";

import {
  refreshSession,
  sendConfirmationCode,
  sendNewAddressCode,
  signOutOtherDevices,
} from "#/api/auth";
import {
  changeAccountAddressApiV1AccountAddressPost as changeAddress,
  checkNewAddressApiV1AccountAddressCheckPost as checkNewAddress,
} from "#/api/generated/account/account";
import { Button } from "#/components/ui/button";
import { useAccountProviders } from "#/hooks/useAccountProviders";
import { authAnswer, authErrorMessage } from "#/lib/auth-errors";
import { loadPage } from "#/lib/page-load";

import { AuthField, AuthForm, FormMistake, text } from "./AuthForm";
import { ConfirmAddress } from "./ConfirmAddress";

type Step =
  | { name: "closed" }
  | { name: "address" }
  /** The codes that went out fix what the user has to prove. */
  | { name: "code"; newAddress: string; hasPassword: boolean }
  | { name: "done"; othersAreOut: boolean };

/**
 * Moves the account to another address, once a code from an email to it is
 * right. A stolen session must not be enough, so mixd's API asks for the
 * account's password too. An account without one gives a code from its current
 * address.
 */
export function ChangeAddress({
  user,
}: {
  user: { id: string; email: string };
}) {
  const { refetch: readProviders } = useAccountProviders(user.id, {
    enabled: false,
  });
  const [step, setStep] = useState<Step>({ name: "closed" });
  const box = useRef<HTMLElement>(null);

  /** Keeps the focus here when a step goes. */
  const close = (next: Step = { name: "closed" }) => {
    box.current?.focus();
    setStep(next);
  };

  const sendCodes = async (newAddress: string, hasPassword: boolean) => {
    await sendNewAddressCode(newAddress);
    if (hasPassword) return;
    try {
      await sendConfirmationCode(user.email);
    } catch (error) {
      throw new FormMistake(
        `Only the email to ${newAddress} went out. ${authErrorMessage(error)}`,
      );
    }
  };

  /**
   * Whether a change that failed was made all the same: its answer can get lost.
   * The session tells, and the page shows it from then on.
   */
  const wasChanged = async (newAddress: string, error: unknown) => {
    const answer = authAnswer(error);
    const isUnclear = !answer?.status || answer.status >= 500;
    if (!isUnclear && answer.code !== "ADDRESS_UNCHANGED") return false;
    const now = await refreshSession().catch(() => undefined);
    return now?.email === newAddress.toLowerCase() && now.email !== user.email;
  };

  /** Goes on after a change, also when the user has left this page. */
  const finish = async (signal: AbortSignal) => {
    const othersAreOut = await signOutOtherDevices();
    try {
      await refreshSession();
      close({ name: "done", othersAreOut });
    } catch {
      if (!signal.aborted) loadPage("/settings/account");
    }
  };

  return (
    <section
      ref={box}
      aria-label="Change address"
      tabIndex={-1}
      className="mt-3 outline-none"
    >
      {step.name === "done" && (
        <p role="status" className="mb-1 text-sm text-text wrap-anywhere">
          Your address is changed. From now on, sign in with {user.email}.{" "}
          {step.othersAreOut
            ? "Your other devices have to sign in again."
            : "mixd couldn't sign out your other devices. If you don't trust one of them, sign out there."}
        </p>
      )}
      {(step.name === "closed" || step.name === "done") && (
        <Button
          variant="ghost"
          size="sm"
          className="-ml-3 text-text-muted mobile-tap-area"
          onClick={() => setStep({ name: "address" })}
        >
          Change address
        </Button>
      )}
      {step.name === "address" && (
        <div className="max-w-xs space-y-4">
          <p className="text-sm text-text-muted wrap-anywhere">
            We'll email a code to the new address. Your account stays on{" "}
            {user.email} until you type that code in here.
          </p>
          <AuthForm
            submitLabel="Email me a code"
            onSubmit={async (fields, signal) => {
              const newAddress = text(fields, "new-address").trim();
              try {
                await checkNewAddress({ new_address: newAddress }, { signal });
              } catch (error) {
                if (!(await wasChanged(newAddress, error))) throw error;
                await finish(signal);
                return undefined;
              }
              const { data } = await readProviders({ throwOnError: true });
              const hasPassword = data?.includes("credential") ?? true;
              await sendCodes(newAddress, hasPassword);
              setStep({ name: "code", newAddress, hasPassword });
              return undefined;
            }}
          >
            <AuthField
              label="New address"
              name="new-address"
              type="email"
              autoComplete="email"
              autoFocus
            />
          </AuthForm>
          <Button variant="ghost" onClick={() => close()}>
            Cancel
          </Button>
        </div>
      )}
      {step.name === "code" && (
        <div className="max-w-xs">
          <ConfirmAddress
            email={step.newAddress}
            sendCode={(address) => sendCodes(address, step.hasPassword)}
            mailNote="It says that the code is for signing in. Here it confirms your new address."
            // The signal isn't passed on: the session must learn of a change that
            // has begun, also when the user has left this page.
            checkCode={async (code, fields) => {
              const proof = step.hasPassword
                ? { password: text(fields, "password") }
                : {
                    current_code: text(fields, "current-code").replace(
                      /\s/g,
                      "",
                    ),
                  };
              try {
                await changeAddress({
                  new_address: step.newAddress,
                  code,
                  ...proof,
                });
              } catch (error) {
                if (!(await wasChanged(step.newAddress, error))) throw error;
              }
            }}
            onConfirmed={finish}
            onCancel={() => close()}
          >
            {step.hasPassword ? (
              <>
                {/* A password manager needs the address that the password is for. */}
                <input
                  hidden
                  readOnly
                  autoComplete="username"
                  value={user.email}
                />
                <AuthField
                  label="Your password"
                  name="password"
                  type="password"
                  autoComplete="current-password"
                />
              </>
            ) : (
              <AuthField
                label={`Code from a second email, to ${user.email}`}
                name="current-code"
                inputMode="numeric"
                autoComplete="off"
              />
            )}
            <p className="text-sm text-text-muted">
              With the change, your other devices have to sign in again.
            </p>
          </ConfirmAddress>
        </div>
      )}
    </section>
  );
}
