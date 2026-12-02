# Frontend

The Python server serves `public/index.html`, `public/app.js`, and `public/app.css`. Run `python3 -m backend.app` from the repository root and open `http://127.0.0.1:8765` in a browser. The page loads its audio sources and connects to the server's caption stream.

1. Select **Guided demo · scripted captions** to try the controls, or choose one sample recording, microphone, or speaker monitor to use local inference.
   If you connect a device after opening the page or see an audio-device warning, choose **Refresh audio sources** beside the selector. Refresh keeps your meeting settings and selects an available source if yours has disappeared. You can still choose the demo or an available recording while live devices are unavailable.
2. Select one or two spoken languages and choose **Start meeting**. English appears between the optional Italian and Vietnamese panes. The spoken-language selection applies to recognition. The pane selection controls which captions are visible.
3. Choose a language from **Language lock** to reprocess the open chunk. With the page focused, **Alt+1** and **Alt+2** select the listed languages and **Alt+0** returns to automatic detection. The dropdown displays the shortcut assignments.
4. Choose **Live drafts** to see provisional transcripts and translations. Choose **On chunk completion** to see the draft transcript first and receive its translation when the chunk is final. Each draft replaces the previous draft for that chunk. Consecutive chunks in one language share a paragraph. A language change starts a new one.
5. Choose **Stop meeting** and wait for the current chunk to finish. Select **Download transcript** when it appears. After an error, check the message and select **Start meeting** to try another run.

The page reconnects to the caption stream after a connection loss and loads the current run's settings and captions. See the [HTTP contract](../docs/api-contract.md) for the payloads.

To reproduce the sample evaluation, choose **Italian + Vietnamese** for the Italian and Vietnamese recordings. For the accented-English recording, choose **English + Vietnamese**. If a spoken language is absent from the selected set, the recognizer must choose from the remaining languages.
