// A 4 Hz tick from a worker: the browser slows page timers down when the window is hidden, but not these.
setInterval(() => postMessage(0), 250);
