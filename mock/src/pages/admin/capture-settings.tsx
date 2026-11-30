import { type FormEvent, useState } from "react";
import { LANGUAGES, RECORDING_LOCATIONS } from "@/data/fixtures.ts";
import { useStore } from "@/data/store.tsx";
import type { TenantSettings } from "@/data/types.ts";
import { Notice, Panel, SaveBar, SelectField, TextField } from "@/ui/index.ts";

const DAY_RANGE = "must be a whole number of days from 1 to 3650";

function dayError(value: string): string | null {
  if (!/^\d+$/.test(value)) return DAY_RANGE;
  const days = Number(value);
  if (days < 1 || days > 3650) return DAY_RANGE;
  return null;
}

export function CaptureSettings() {
  const { settings, saveSettings } = useStore();
  const [draft, setDraft] = useState(settings);
  const [retention, setRetention] = useState(String(settings.recordingRetentionDays));
  const [lifetime, setLifetime] = useState(String(settings.eventLifetimeDays));
  const [errors, setErrors] = useState<{ retention?: string; lifetime?: string }>({});
  const [saved, setSaved] = useState(false);

  const dirty =
    draft.language !== settings.language ||
    draft.recordingLocation !== settings.recordingLocation ||
    retention !== String(settings.recordingRetentionDays) ||
    lifetime !== String(settings.eventLifetimeDays);

  function patch(change: Partial<TenantSettings>) {
    setDraft((current) => ({ ...current, ...change }));
    setSaved(false);
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = { retention: dayError(retention) ?? undefined, lifetime: dayError(lifetime) ?? undefined };
    setErrors(next);
    if (next.retention || next.lifetime) return;
    saveSettings({
      ...draft,
      recordingRetentionDays: Number(retention),
      eventLifetimeDays: Number(lifetime),
    });
    setSaved(true);
  }

  function reset() {
    setDraft(settings);
    setRetention(String(settings.recordingRetentionDays));
    setLifetime(String(settings.eventLifetimeDays));
    setErrors({});
    setSaved(false);
  }

  return (
    <form className="grid max-w-2xl gap-6" noValidate onSubmit={onSubmit}>
      <Panel
        title="Capture"
        description="Language and where recordings sit are hot settings. They apply to every session in the tenant."
      >
        <div className="grid gap-5 sm:grid-cols-2">
          <SelectField
            label="Language"
            value={draft.language}
            options={LANGUAGES}
            onChange={(event) => {
              patch({ language: event.target.value });
            }}
          />
          <SelectField
            label="Recording location"
            value={draft.recordingLocation}
            options={RECORDING_LOCATIONS}
            onChange={(event) => {
              patch({ recordingLocation: event.target.value });
            }}
          />
        </div>
      </Panel>
      <Panel
        title="Retention"
        description="Deleting a session removes its audio and turns immediately. These limits cover what is left alone."
      >
        <div className="grid gap-5 sm:grid-cols-2">
          <TextField
            label="Recording retention (days)"
            type="number"
            min={1}
            max={3650}
            value={retention}
            error={errors.retention}
            hint="How long a recording is kept after its session ends."
            onChange={(event) => {
              setRetention(event.target.value);
              setSaved(false);
            }}
          />
          <TextField
            label="Published event lifetime (days)"
            type="number"
            min={1}
            max={3650}
            value={lifetime}
            error={errors.lifetime}
            hint="How long a finished turn stays available to Sensemaker."
            onChange={(event) => {
              setLifetime(event.target.value);
              setSaved(false);
            }}
          />
        </div>
      </Panel>
      {errors.retention || errors.lifetime ? (
        <Notice tone="danger">Fix the highlighted fields before saving.</Notice>
      ) : null}
      <SaveBar dirty={dirty} saved={saved} onReset={reset} />
    </form>
  );
}
