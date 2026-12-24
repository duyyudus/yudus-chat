/** It took too long. */
export class NoAnswer extends Error {
  constructor() {
    super("No answer");
  }
}

/** What `ask` returns, if that is there in time and before `stop`; else it is given up. */
export const within = async <T>(
  ms: number,
  ask: (signal: AbortSignal) => Promise<T>,
  stop?: AbortSignal,
): Promise<T> => {
  stop?.throwIfAborted();
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, no) => {
    const giveUp = (why: unknown) => {
      no(why);
      ctrl.abort();
    };
    timer = setTimeout(() => giveUp(new NoAnswer()), ms);
    stop?.addEventListener("abort", () => giveUp(stop.reason), { signal: ctrl.signal });
  });
  try {
    return await Promise.race([ask(ctrl.signal), late]);
  } finally {
    clearTimeout(timer);
    ctrl.abort(); // nobody listens to it any more
  }
};
