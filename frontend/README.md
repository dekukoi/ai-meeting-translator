# Meeting page

Run `python3 -m backend.app` from the repository root and open [the meeting page](http://127.0.0.1:8765). The Python server serves the files in `public/` and streams caption updates to the browser.

## Set up a meeting

1. Choose **Desktop Audio + Microphone** to capture call playback and your voice together using the system defaults. Choose **Desktop Audio** for playback alone or **Microphone** for room speech. **Automatic (system default)** follows the system device, including changes during a meeting. Select a named device to keep using it. **Refresh audio sources** updates the list when you connect or disconnect a device.
2. For a practice run, choose **Guided demo · scripted captions**. A sample recording uses local inference. If models or packages are missing, the page offers the setup guide and a shortcut to the demo.
3. Set **Other speaker’s language** and **My language** to the languages you expect to hear. Choose **No second language** for a meeting with one spoken language. **Shared language** independently sets the language everyone reads. The defaults are Italian for the other speaker, Vietnamese for you, and English for the shared pane.
4. Choose **Start meeting** or **Start demo**. The page logs caption text locally for evaluation. The recognition device is under **Advanced setup**.

## Read live captions

On desktop the wider shared pane sits between **Other speaker** and **You**. On a phone the shared pane appears first. Each speaker pane shows the original speech in that speaker’s language. The shared pane shows both speakers in the selected shared language. Speech already in that language appears there directly. All tabs use the same shared language for the meeting. With combined capture, the desktop monitor uses **Other speaker’s language** and the microphone uses **My language**. The **Other speaker** pane also shows your microphone speech translated into their language.

Open **Caption settings** to change translation timing or language lock during a meeting. **While people speak** shows draft translations that can change. **After each speech chunk** shows the draft transcript and translates when the chunk ends. Consecutive chunks from the same input in the same language share a paragraph.

**Language lock** reprocesses the open speech chunk. With the page focused, **Alt+1** and **Alt+2** select the listed spoken languages. **Alt+0** restores the configured speaker languages in combined capture and automatic detection with other sources.

Choose **Stop meeting** or **Stop demo** and wait for the current chunk to finish. When final text is available, select **Download transcript** above the captions.
