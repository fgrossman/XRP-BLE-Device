// Print XRPWeb's current directory command ("tree") or readConnectInfo command
// ("connect"), taken from commandstoxrpmgr.ts. The isrunning write stays in:
// XRPWeb does it on every connect.
//   node gen_connect_cmd.cjs <commandstoxrpmgr.ts> tree|connect
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const C = {};
const between = (s, a, b) => { const i = s.indexOf(a); if (i < 0) throw new Error(a); return s.slice(i + a.length, s.indexOf(b, i)); };
for (const name of ['FS_TREE_CMD', 'VERSION_INFO_CMD', 'OLD_BLE_DELAY_MS'])
    C[name] = new Function('return (' + between(src, 'private static readonly ' + name + ' =', ';\n') + '\n)')();
C.oneWriteCmd = new Function('body', 'delayMs', "endMarker = ''",
    between(src, "private static oneWriteCmd(body: string, delayMs: number, endMarker: string = ''): string {", '\n    }\n'));
if (process.argv[3] === 'tree') {
    process.stdout.write(C.oneWriteCmd(C.FS_TREE_CMD, C.OLD_BLE_DELAY_MS));
} else {
    const code = 'const body =' + between(src.slice(src.indexOf('async readConnectInfo')), 'const body =', 'const { lines');
    process.stdout.write(new Function('CommandToXRPMgr', 'DONE', code + '\nreturn cmd;')(C, '###CONNECT INFO DONE###'));
}
