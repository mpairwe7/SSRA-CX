/**
 * The switches of the admin dashboard for documents (ADR-059): adding files to the chat, and having
 * them read. They only take away what the settings of the deployment allow, so a stolen session can
 * close these features but never open one that is closed.
 *
 * They live in the memory of this process. A restart turns both on again, and the settings are the
 * place for a decision that has to last.
 */

export const DOCUMENT_SWITCHES = Object.freeze(["attachments", "reading"]);

/** @param {() => Date} [now] */
export function createDocumentSwitches(now = () => new Date()) {
  const switches = new Map(
    DOCUMENT_SWITCHES.map((name) => [name, { on: true, changed_at: null, changed_by: null }]),
  );
  const isOn = (name) => switches.get(name).on;
  return {
    /** Nothing can be read that nobody can add, so attachments count for the reading too. */
    allowed: (name) => isOn("attachments") && isOn(name),
    set(name, on, changedBy) {
      if (isOn(name) === on) return false;
      switches.set(name, { on, changed_at: now().toISOString(), changed_by: changedBy });
      return true;
    },
    view: () => DOCUMENT_SWITCHES.map((name) => ({ name, ...switches.get(name) })),
  };
}
