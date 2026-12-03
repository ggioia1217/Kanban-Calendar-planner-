# Tech Inventory

A small inventory program for IT equipment and office supplies. One PC runs it, and you use it from
that PC's browser **or from your phone** on the same network. Data is kept in one file,
`data/inventory.db`, and label photos go in `data/photos/`. Back up the `data` folder.

## What it does

- **Tech**: laptops, desktops, monitors, IP phones, docks, keyboards, mice, combos, printers and more.
  Each item gets an asset tag (`IT-00001`…) and a **QR code** that opens the item's page.
  Each item stores the computer name, who has it, make, model, serial number, status, location,
  purchase and warranty dates, notes, and specs for its type (CPU, RAM, storage and OS for computers;
  size and resolution for monitors; MAC and extension for phones, and so on).
- **Add by photo**: take a picture of the model/serial sticker. Barcodes on the label are read
  right away in the browser. If you add an Anthropic API key in Settings, the text on the label is
  read too, and the model's specs are looked up online and filled into the form for you to check.
- **Scan to assign**: scan an item's QR code with your phone's Camera app. Its page opens with
  **Assign** and **Unassign** buttons. Every change is logged in the item's history.
- **People**: see who has what. Use "Return everything" when someone leaves.
- **Decommissioning**: statuses are In Stock, Assigned, In Repair, Pending Decommission,
  Decommissioned and Lost/Stolen. Computers have a "Drive wiped" field.
  Decommissioned items stay on record but are hidden from the main list.
- **Supplies**: ink and toner (with which printer each one fits), office supplies and cables.
  Use the +/− buttons, a "Stock count" page for walking the shelves, and low-stock alerts on the
  dashboard. You can print QR shelf labels that open a quick "Took 1 / Added 1" page.
- **Windows spec collector**: run `collect_specs.ps1` (download it from Settings) on any Windows
  computer. It adds or updates that machine with its name, serial, make, model, CPU, RAM, drives,
  OS, MAC and logged-in user.
- **CSV import and export**: works with Excel. Import your existing spreadsheet to get started.

## Install and run (Windows)

1. Install Python 3.10 or newer from python.org. Tick **"Add python.exe to PATH"** during setup.
2. Copy this `tech-inventory` folder to the PC that will host it.
3. Double-click **`start_windows.bat`**. The first run installs what it needs.
4. The window shows two addresses:
   - On this PC: `http://localhost:5000`
   - On your phone: `http://192.168.x.x:5000`

When Windows Firewall asks, allow Python on **Private networks**. If your phone can't connect,
open port 5000 in the firewall for private networks.

On macOS or Linux, run `./start_mac_linux.sh` instead.

### Before you print labels

The QR codes contain this PC's address. If the address changes, printed labels stop opening the
app. Before you print:

- Give the PC a **reserved IP** in your router/DHCP, or a DNS name.
- Enter that address in **Settings → QR base address**.

Every label also shows the tag in plain text, so you can always type it in or find it on the Scan page.

### Turn on automatic label reading (optional)

1. Create an API key at console.anthropic.com.
2. Paste it into **Settings**.

Each photo costs a few cents or less. Without a key, barcode reading still works.

### Set a password

Anyone on your network can open the app until you set one. Go to **Settings → Password**.

## Phone tips

- **Scanning**: use the phone's normal Camera app and tap the link it shows. In-page scanning also
  works: the Scan page can read a QR code or barcode from a photo you take. The live camera view
  needs HTTPS, so the Camera app is the simplest way.
- **Adding tech**: go to **+ Add**, tap the photo box and choose "Take photo". Fill the label
  with the photo and keep it sharp.
- Add the app to your home screen: in the browser menu, choose "Add to Home Screen".

## Typical workflows

- **New laptop arrives**: + Add → photo of the label → check the fields → Save → print the label →
  run `collect_specs.ps1` on it after imaging to fill in the exact specs.
- **Hand out a device**: scan its QR → type the person's name → Assign.
- **Device comes back**: scan → Unassign → choose In Stock, In Repair or Pending Decommission.
- **Retire an old desktop**: scan → set Status to Decommissioned, with a note such as
  "wiped with DBAN, sent to recycler". Record the wipe in the "Drive wiped" field.
- **Monthly supply count**: Supplies → Do a stock count.

## Files

| File | Purpose |
|---|---|
| `app.py` | The web app (Flask + SQLite) |
| `identify.py` | Reads label photos with the Claude API (optional) |
| `collect_specs.ps1` | Windows spec collector (Settings fills in the server address and token when you download it) |
| `static/vendor/zxing.min.js` | Barcode/QR reader (ZXing, Apache-2.0) |
| `data/` | Your database and photos. Created on first run. **Back this up.** |
