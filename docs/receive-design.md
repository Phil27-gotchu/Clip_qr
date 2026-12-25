# ClipQR Receive screens — Figma implementation reference

Source: Figma file `4bJYr9DurqlwoUAcG4C7se`, Page 1 (`0:1`), read with session `b8fd4cfd-0404-4a15-ac84-94a8d5f4b4cc`. Measurements are Figma canvas px. This is a read-only inspection; screenshots were not exported.

## Shared visual system

- Typeface: Inter. Main product text is `Inter Semi Bold`; body/help is `Inter Regular`.
- Main blue `#005FB8`; primary text `#20242B` desktop / `#172234` phone; secondary text `#4D596C` desktop / `#4E5B70` phone; pale blue `#E7F1FC`; white `#FFFFFF`.
- Windows light flyout `#F7F9FC`, border `#D6DDE8`, radius 10, shadow `0 8px 22px #03091c4a`. Dark interrupted state uses panel `#222B39`, text `#F5F7FC`, muted `#B8C3D3`, action fill `#9DC8FF`.
- Phone page background `#F7F9FC`; green connected status `#E3F3EA` / `#16633E`.
- Captions are documentation labels, not app UI: pale `#EEF2F9`, 8px radius, padding 7px 12px, 10px Inter Semi Bold `#315682` + 13px Inter Semi Bold `#202C3D`.

## Phone screens (priority)

All eight frames are 390×829. Outer frame has 10px vertical gap between its 49px caption and the 770px browser mock. Mobile browser shell is x=0,y=59, 390×770, radius 19; browser chrome x=1,y=1, 388×62, white, vertical gap 5, padding 8px 19px. Status row is 350×16 (time 12px Semi Bold); address pill x=19,y=29,350×25, #F7F9FC, radius 8, 11px Semi Bold domain. Browser page x=1,y=63,388×686, vertical auto-layout, padding top/right/bottom/left 17/22/9/22, gap 16. Inner content width 344. Home indicator at x=1,y=749,388×20; centered 115×4, radius 2.

| Screen | Frame ID | Main layout/content |
|---|---|---|
| 01 Waiting for approval | `4:1010` | `Current action` x22 y64, 344×529 (its visible region begins 476px high in extracted node, with lower action area separate at y609). Center PC tile 64×64, blue-tinted; heading “Connecting to PC” 28/38 Semi Bold, then “Check this code on your PC and select Connect.” 15/20. Code panel 344×105, #E7F1FC, radius 15, code “482 716” 36/49 blue, “Waiting for approval…” 13/18. Note “Nothing can be sent until you approve on your PC.” Cancel button 344×48, then encrypted-transfer note. |
| 02 Send to PC | `4:1013` | Green `Connected` pill 91×25 in header. Heading “Send to PC” 28/38, supporting 15/20. White input card x0 y78, 344×126, radius 12; text field 318×48, placeholder 16/22; Paste control. Blue-tinted Send text button 344×48. “or send a file” divider. Photos and Camera side-by-side 167×48; Choose files 344×48. “Recent transfers” and “Nothing sent yet.” Bottom Disconnect 344×48 and encrypted note. |
| 03 Review a link | `4:1016` | Same connected header. Heading “Send to PC”; “Check the address before you send it.” Input card 344×68 with URL `https://github.com/example/project` (16/22). Domain confirmation card 344×61, #E7F1FC, radius 12; `github.com` (13/18 Semi Bold), “ClipQR doesn’t open or preview the link.” Send link primary blue button 344×48; Back to sending secondary 344×48; Disconnect and encrypted note. |
| 04 Review selected media | `4:1019` | Same connected header. Heading “Review your files”; “3 items selected · 508 MB”. Three white file rows 344×66, radius 10, gap 7; icon tile 34×34 #E7F1FC; names 14/19 Semi Bold and sizes 12/16 Regular: `IMG_2840.JPG` 3.2 MB, `IMG_2841.MOV` 503 MB, `Document.pdf` 1.8 MB. Add more 344×48. Blue guidance card “Original files” (13/18) and privacy detail about compression/location metadata (13/18). Send 3 files primary, Back secondary, privacy note. |
| 05 Sending files | `4:1022` | Connected header. “Sending to PC” 28/38; “File 2 of 3” 15/20. Progress labels “345 MB of 508 MB” and “68%” 14/19, “About 9 seconds left” 13/18. Batch file status lists saved `IMG_2840.JPG`, sending `IMG_2841.MOV`, queued `Document.pdf`; “Keep this page open” guidance. Cancel transfer and Disconnect actions. |
| 06 Transfer complete | `4:1025` | Connected header. “Sent successfully” 28/38, “3 files · 508 MB” 15/20, “Saved on your PC” green 14/19, location `Downloads\ClipQR` 13/18, “Open ClipQR on your PC to find your files.” 13/18. Primary “Send something else” and secondary “Disconnect”. |
| 07 Reconnecting | `4:1028` | Dark browser shell `#172132`; status text light. Header status pill `#293D5B`, “Reconnecting” `#AED1FF`. “Connection interrupted” 28/38; “Return to this page and stay on the same network.” 15/20; “Trying to reconnect…” and “Your PC keeps the session open for up to 30 seconds.” Dark-theme body, Disconnect action. |
| 08 Session ended | `4:1031` | Light shell. “Session ended” 28/38; “To send again, open Receive on your PC and scan a new code.” 15/20. Callout “Saved files stay on your PC” and “Links and text from this session are cleared.” 13/18. “You can close this tab.” action; “No active connection” status. |

Phone IDs for key repeated/unique nodes: `4:1364` browser chrome and `4:1378` browser page (01); 02 page `4:1422`, 03 `4:1489`, 04 `4:1548`; 05 page `4:1632`, 06 `4:1712`, 07 `4:1764`, 08 `4:1813`. Main content roots: `4:1385`, `4:1432`, `4:1499`, `4:1558`, `4:1642`, `4:1722`, `4:1774`, `4:1820`.

## Windows Receive screens

Each top-level screen is 438×525; Windows desktop/tray mock is 438×466 starting at y=59, taskbar 438×44 at y=422. Standard taskbar notification area is x=224,y=4.5,201×35; app tray icon is 32×32 with 18×18 glyph. Frame IDs and flyout geometry below are measured relative to each `Windows desktop and tray` child; `Receive flyout` content is 270px wide inside a 300px panel with 15px inset. Standard header 270×26, app mark 26×26, title 16/22, close glyph 16×16. Main Windows title 19/26, support 12/16, row title 12–13/18, secondary 11/15, button labels 12/16.

| Screen | Frame ID | Panel ID / geometry | Distinct content |
|---|---|---|---|
| 01 Receive entry | `4:2` | `4:37`, x121 y136, 300×276 | Header includes Receive action `4:1036` (85×26). “Choose what to share”; Clipboard empty; Local file, Web link, Wi-Fi network rows. |
| 02 Preparing | `4:86` | `4:1042`, x121 y184, 300×228 | “Receive from phone”; 42×42 loader tile; “Preparing secure connection…”; Cancel. |
| 03 Scan to connect | `4:170` | `4:1061`, x121 y15, 300×397 | “Receive from phone”; “Scan with your phone camera.” QR quiet-zone panel 168×168 with 128×128 content; “Expires in 01:58”; “Encrypted direct transfer”; same-network helper; Cancel. |
| 04 Approve phone | `4:254` | `4:1089`, x121 y76, 300×336 | “Connect this phone?”; iPhone / Safari · iOS card 270×51; verification panel 270×75 with `482 716` at 28px; approval countdown; Reject and Connect. |
| 05 Connected and ready | `4:338` | `4:1117`, x121 y97, 300×315 | iPhone / Securely connected row; “Ready to receive”; Downloads\ClipQR path row 270×36; idle timeout helper; Stop receiving. |
| 06 Receiving a file | `4:422` | `4:1148`, x121 y84, 300×328 | “Receiving from iPhone”, “File 2 of 3”; file row; progress track 235×6 with 160px blue fill (68%); 342 MB of 503 MB; speed/ETA; Cancel transfer, Stop receiving. |
| 07 Recently received | `4:506` | `4:1177`, x121 y18, 300×394 | iPhone connected; recent link/PDF/video rows (51px each), Copy/Show; View all, Open folder; note links/text disappear after session; Stop receiving. |
| 08 Session activity | `4:590` | `4:1225`, x121 y9, 300×403 | iPhone connected; four activity rows (43px each); Copy/Show; Clear activity, Open folder; note clearing activity does not delete files; Stop receiving. |
| 09 Pairing code expired | `4:674` | `4:1281`, x121 y157, 300×255 | Timer icon tile 38×38; “This code has expired”; explanatory copy; blue Refresh code 270×32; Cancel. |
| 10 Network changed | `4:758` | `4:1301`, x121 y173, 300×239, dark | Panel `#222B39`; “Connection stopped”; network-change reason; saved files path; “Connect again” button (`#9DC8FF`). |
| 11 Connected tray menu | `4:842` | Tray context menu `4:1320`, x160 y246, 221×166 | Menu rows: Open ClipQR, Phone connected, Open received files, Stop receiving, Quit. `Open received files` row `4:1328`. |
| 12 Link received notification | `4:926` | Notification `4:1342`, x121 y210, 300×202 | Header ClipQR; “Link received from your phone”; github.com; “Nothing was copied to your clipboard.”; Copy and Review actions. |

Selected exact Windows strings and text IDs: screen 03 heading/subtitle `4:1070`/`4:1071`; 04 heading/code/expiry `4:1098`/`4:1107`/`4:1108`; 05 ready/path `4:1134`/`4:1140`; 06 title/progress `4:1157`/`4:1168`/`4:1169`; 07 heading/link `4:1189`/`4:1195`; 08 heading `4:1237`; 09 expiry text/button `4:1293`/`4:1296`; 10 connection text/button `4:1313`/`4:1317`; 11 menu title `4:1324` and action `4:1335`; 12 heading/domain `4:1351`/`4:1355`.

## Implementation notes / verification limits

- Keep Windows flyout anchored to the tray/taskbar context; flyout x/y varies by state to stay above the taskbar. Preserve the 300px panel width and 15px content inset.
- On phone, the browser shell and browser address/status chrome are part of the reference presentation; main app content stays 344px wide at the 390px frame.
- Receive v2 adds the active transport label and failure details. Show **Encrypted via server** only for relay, and use the remaining recovery time from the active session instead of the reference's fixed 30-second copy.
- Text shown in sample states (pairing codes, time, transfer progress, filenames) is reference/demo content, not a real credential or dynamic-data contract. Do not use the Figma demo QR as a pairing token.
- Verified all 12 Windows frame IDs and all 8 phone frame IDs, dimensions, selected child IDs, and representative layout/type/color values through compact read-only Figma Plugin API queries. Full leaf-by-leaf icon vector path audit and screenshots were not part of this pass.
