// Print the Python that XRPWeb's BluetoothConnection.readFileFast sends the
// first time (helper definition + call), so it can be checked or run through
// the bridge (verify_xrpweb.py).
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const a = src.indexOf('private static readonly FILE_HELPER =');
const body = src.slice(src.indexOf('=', a) + 1, src.indexOf(';\n', a));
const C = { XPP_FILE_ACK: 0x7f, FILE_CHUNK: 235, FILE_WINDOW: 32 };
const helper = new Function('BluetoothConnection', 'return (' + body + ')')(C);
process.stdout.write(helper + '__xf(' + JSON.stringify(process.argv[3]) + ',' + Number(process.argv[4]) + ')\n');
