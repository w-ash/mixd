import { Button } from "#/components/ui/button";

const DEFAULT_SUGGESTIONS = [
  "Build me a Friday-night dinner playlist",
  "Find tracks I loved last year but haven't played recently",
  "Make an upbeat workout mix from my starred tracks",
];

export function SuggestedQuestions({
  onSelect,
}: {
  onSelect: (question: string) => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col items-center justify-center-safe gap-6 overflow-y-auto overscroll-contain px-4 py-4 text-center animate-fade-up">
      <p className="max-w-xs font-body text-sm text-text-muted">
        Ask the assistant to shape a playlist from your listening history.
      </p>
      <div className="flex w-full max-w-sm flex-col gap-2">
        {DEFAULT_SUGGESTIONS.map((q) => (
          <Button
            key={q}
            type="button"
            variant="outline"
            size="sm"
            className="h-auto min-h-11 justify-start whitespace-normal rounded-lg px-4 py-3 text-left leading-snug font-normal"
            onClick={() => onSelect(q)}
          >
            {q}
          </Button>
        ))}
      </div>
    </div>
  );
}
