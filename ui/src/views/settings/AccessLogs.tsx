import { useId, useRef, useState, type FormEvent } from "react";
import { messageOf, sendForm, type AccessLogReply } from "../../api/client";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { Section } from "../../components/Section";
import { announceChange } from "../../lib/changes";
import { PRIMARY } from "../../lib/styles";

type Said = { text: string; problem: boolean } | null;

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px]";

function summaryOf(reply: AccessLogReply): string {
  const lineWord = reply.lines === 1 ? "line" : "lines";
  const openingWord = reply.recorded === 1 ? "opening" : "openings";
  let text = `Read ${reply.lines} ${lineWord}: ${reply.recorded} ${openingWord} recorded, ${reply.repeated} already known`;
  if (reply.unknown > 0) {
    text += `, ${reply.unknown} for files not scanned`;
    const examples = reply.unknown_examples.filter(Boolean);
    if (examples.length > 0) text += `, such as ${examples.join(", ")}`;
  }
  return `${text}.`;
}

export function AccessLogsSection() {
  const chooser = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const id = useId();

  async function submit(event: FormEvent) {
    event.preventDefault();
    const log = chooser.current?.files?.[0];
    if (!log) {
      setSaid({ text: "Choose the access log to import first.", problem: true });
      return;
    }
    const form = new FormData();
    form.append("log", log);
    setBusy(true);
    setSaid(null);
    try {
      const reply = await sendForm<AccessLogReply>("/api/settings/access-log", form);
      setSaid({ text: summaryOf(reply), problem: false });
      if (chooser.current) chooser.current.value = "";
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Access logs">
      <p className="mb-4 max-w-3xl text-sm text-muted">
        Import your storage system&apos;s access log as a CSV file with the columns path and time; a user column may be
        there too, and ffdrive does not keep it. Files opened often count as more important, so clean-up leaves them
        alone.
      </p>
      <form onSubmit={submit} className="flex max-w-3xl items-end gap-3">
        <Field id={id} label="Access log (CSV)" className="min-w-0 flex-1">
          <input
            id={id}
            ref={chooser}
            type="file"
            accept=".csv,text/csv"
            onChange={() => setSaid(null)}
            className={`${INPUT} py-1.5 file:mr-3 file:rounded file:border-0 file:bg-cobalt-soft file:px-3 file:py-1 file:text-sm file:font-medium file:text-cobalt`}
          />
        </Field>
        <button type="submit" disabled={busy} className={PRIMARY}>Import</button>
      </form>
      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mt-2 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}
    </Section>
  );
}
