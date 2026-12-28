import { MobileBottomNav } from "#/components/layout/MobileBottomNav";
import { RouteOutlet } from "#/components/layout/RouteOutlet";
import { SkipToMainContent } from "#/components/layout/SkipToMainContent";
import { NowPlayingBar } from "#/components/now-playing/NowPlayingBar";
import { MixdLogo } from "#/components/shared/MixdLogo";

export function MobileShell() {
  return (
    <div className="flex min-h-svh flex-col">
      <SkipToMainContent />

      <header className="sticky top-0 z-30 flex h-14 items-center justify-center border-b border-border bg-surface-sunken px-4">
        <MixdLogo />
      </header>

      <main
        id="main-content"
        className="flex-1 px-4 pt-6 pb-[calc(6rem+env(safe-area-inset-bottom)+var(--now-playing-height))]"
      >
        <RouteOutlet />
      </main>

      <NowPlayingBar className="fixed inset-x-0 bottom-(--mobile-nav-height)" />
      <MobileBottomNav />
    </div>
  );
}
