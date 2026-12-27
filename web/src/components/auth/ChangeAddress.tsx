import { useRef, useState } from "react";

import {
  refreshSession,
  sendConfirmationCode,
  sendNewAddressCode,
} from "#/api/auth";
import {
  changeAccountAddressApiV1AccountAddressPost as changeAddress,
  checkNewAddressApiV1AccountAddressCheckPost as checkNewAddress,
} from "#/api/generated/account/account";
import { Button } from "#/components/ui/button";
import { useHasPassword } from "#/hooks/useAccountProviders";
import { loadPage } from "#/lib/page-load";

import { AuthField, AuthForm, text } from "./AuthForm";
import { ConfirmAddress } from "./ConfirmAddress";

type Step = "closed" | "address" | "code" | "done";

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
  const hasPassword = useHasPassword(user.id);
  const [step, setStep] = useState<Step>("closed");
  const [newAddress, setNewAddress] = useState("");
  const box = useRef<HTMLElement>(null);

  /** Keeps the focus here when a step goes. */
  const close = (next: "closed" | "done") => {
    box.current?.focus();
    setStep(next);
  };

  const sendCodes = async (address: string) => {
    await sendNewAddressCode(address);
    if (!hasPassword) await sendConfirmationCode(user.email);
  };

  return (
    <section
      ref={box}
      aria-label="Change address"
      tabIndex={-1}
      className="mt-3 outline-none"
    >
      {step === "done" && (
        <p role="status" className="mb-1 text-sm text-text wrap-anywhere">
          Your address is changed. From now on, sign in with {user.email}.
        </p>
      )}
      {(step === "closed" || step === "done") && (
        <Button
          variant="ghost"
          size="sm"
          className="-ml-3 text-text-muted mobile-tap-area"
          onClick={() => setStep("address")}
        >
          Change address
        </Button>
      )}
      {step === "address" && (
        <div className="max-w-xs space-y-4">
          <p className="text-sm text-text-muted wrap-anywhere">
            We'll email a code to the new address. Your account stays on{" "}
            {user.email} until you type that code in here.
          </p>
          <AuthForm
            submitLabel="Email me a code"
            onSubmit={async (fields, signal) => {
              const address = text(fields, "new-address").trim();
              await checkNewAddress({ new_address: address }, { signal });
              await sendCodes(address);
              setNewAddress(address);
              setStep("code");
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
          <Button variant="ghost" onClick={() => close("closed")}>
            Cancel
          </Button>
        </div>
      )}
      {step === "code" && (
        <div className="max-w-xs">
          <ConfirmAddress
            email={newAddress}
            sendCode={sendCodes}
            mailNote="It says that the code is for signing in. Here it confirms your new address."
            // The signal isn't passed on: the session must learn of a change that
            // has begun, also when the user has left this page.
            checkCode={(code, fields) =>
              changeAddress({
                new_address: newAddress,
                code,
                ...(hasPassword
                  ? { password: text(fields, "password") }
                  : {
                      current_code: text(fields, "current-code").replace(
                        /\s/g,
                        "",
                      ),
                    }),
              })
            }
            onConfirmed={async (signal) => {
              try {
                await refreshSession();
                close("done");
              } catch {
                if (!signal.aborted) loadPage("/settings/account");
              }
            }}
            onCancel={() => close("closed")}
          >
            {hasPassword ? (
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
          </ConfirmAddress>
        </div>
      )}
    </section>
  );
}
