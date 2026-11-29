#!/usr/bin/env python3
"""Raw-USB-Terminal für PCR532 (VID 2341 / PID 0043, defekte CDC-Deskriptoren).

Das Daten-Interface ist Nr. 2 (Bulk IN 0x83 / OUT 0x02), das Control-Interface Nr. 1.
Linux' cdc_acm bindet wegen der falschen Union-Deskriptoren nicht, daher libusb.

Benutzung:
  ./cdcacmbridge.py                 # interaktives Terminal (Strg+C beendet)
  ./cdcacmbridge.py -c "hw ver"     # einen Befehl senden, Antwort ausgeben
  ./cdcacmbridge.py --pty           # PTY anlegen, Pfad ausgeben (für ./pm3 -p /dev/pts/N)
  ./cdcacmbridge.py -h              # Show help
      
Benötigt root oder die udev-Regel (MODE=0666).
Recommended file in /etc/udev/rules.d/99-pm-rule with content: ATTRS{idVendor}=="2341", SUBSYSTEMS=="usb", ACTION=="add", MODE="0666", GROUP="plugdev"
"""

import argparse, os, select, struct, sys, threading, time
import usb.core, usb.util

__version__ = "1.0.0"

VID, PID = 0x2341, 0x0043
CTRL_IF, DATA_IF = 1, 2
EP_IN, EP_OUT = 0x83, 0x02

class globs:
    params = None
    master = None
    slave = None

def open_dev(baud):
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if dev is None:
        raise RuntimeError("Gerät 2341:0043 nicht gefunden")
    for i in (CTRL_IF, DATA_IF):
        try:
            if dev.is_kernel_driver_active(i):
                dev.detach_kernel_driver(i)
        except (usb.core.USBError, NotImplementedError):
            pass
    try:
        dev.set_configuration()
    except usb.core.USBError:
        pass  # evtl. schon konfiguriert (Mass Storage hält Interface 0)
    for i in (CTRL_IF, DATA_IF):
        try:
            usb.util.claim_interface(dev, i)
        except usb.core.USBError as e:
            closeF(globs.master)
            closeF(globs.slave)
            print(f"warn: Interface {i} nicht belegbar: {e}", file=sys.stderr)

    # CDC: SET_LINE_CODING + SET_CONTROL_LINE_STATE (DTR|RTS); best effort
    try:
        dev.ctrl_transfer(0x21, 0x20, 0, CTRL_IF, struct.pack("<IBBB", baud, 0, 0, 8))
        dev.ctrl_transfer(0x21, 0x22, 0x03, CTRL_IF, None)
    except usb.core.USBError as e:
        print(f"warn: Line-Coding fehlgeschlagen ({e}) - meist unkritisch", file=sys.stderr)
    return dev


def reader(dev, sink, stop):
    while not stop.is_set():
        try:
            data = bytes(dev.read(EP_IN, 512, timeout=200))
            if data:
                if globs.params.remotecontrol:
                    remotecontrol(globs.params, data)
                sink(data)
        except usb.core.USBTimeoutError:
            pass
        except usb.core.USBError as e:
            print(f"\nRead-Fehler: {e}", file=sys.stderr)
            stop.set()

def remotecontrol(a, data):
    data = data.strip()
    if a.verbose:
        print("dev:"+str(data))
    if b"exiT!" in data:
        a.repeat = False
    if b"sayhello" in data:
        os.popen("espeak hello")
    if b"unlock" in data:
        os.popen("wall unlock command")

def closeF(handle):
    try:
        os.close(handle)
    except:
        pass
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--cmd", help="einzelnen Befehl senden")
    ap.add_argument("--hex", help="Rohbytes (hex) senden, Antwort als Hex ausgeben")
    ap.add_argument("--pty", action="store_true", help="PTY-Bridge für proxmark3-Client")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--wait", type=float, default=2.0, help="Wartezeit für -c (s)")
    ap.add_argument("-r", "--repeat", action="store_true", help="Repeat after disconnect")
    ap.add_argument("-R", "--remotecontrol", action="store_true", help="Enable remote command execution")    
    ap.add_argument("-X", "--exitkeyword", default="exiT!", help="Set keyword to exit while loop")
    ap.add_argument("-v", "--verbose", action="store_true", help="Verbosity 0..9", default=0)
    a = ap.parse_args()
    globs.params = a
    a.exitkeyword = bytes(a.exitkeyword.strip(), "utf-8")

    dev = None 

    while True:
        print(os.getpid())
        try:
            dev = open_dev(a.baud)
            stop = threading.Event()

            if a.hex is not None:
                out = []
                t = threading.Thread(target=reader, args=(dev, out.append, stop), daemon=True)
                t.start()
                dev.write(EP_OUT, bytes.fromhex(a.hex.replace(" ", "")))
                time.sleep(a.wait)
                stop.set(); t.join()
                print(b"".join(out).hex(" "))
                return

            if a.cmd is not None:
                out = []
                t = threading.Thread(target=reader, args=(dev, out.append, stop), daemon=True)
                t.start()
                dev.write(EP_OUT, a.cmd.encode() + b"\n")
                time.sleep(a.wait)
                stop.set(); t.join()
                sys.stdout.write(b"".join(out).decode(errors="replace"))
                return

            if a.pty:
                if not globs.master and (not globs.slave):
                    # in case, one is active:
                    closeF(globs.master)
                    closeF(globs.slave)
                    globs.master, globs.slave = os.openpty()
                print("PTY:", os.ttyname(globs.slave), flush=True)
                t = threading.Thread(target=reader, args=(dev, lambda d: os.write(globs.master, d), stop), daemon=True)
                t.start()
                try:
                    while not stop.is_set():
                        if select.select([globs.master], [], [], 0.2)[0]:
                            data = os.read(globs.master, 512)
                            if data:
                                dev.write(EP_OUT, data)
                                if a.verbose:
                                    print(data)
                                if data.strip() == a.exitkeyword:
                                    a.repeat = False
                                    stop.set()
                                    if a.verbose:
                                        print("Exit loop...")
                                if a.remotecontrol:
                                    remotecontrol(a, data)
                except KeyboardInterrupt:
                    a.repeat = False
                if a.repeat:
                    continue
                else:
                    return

            t = threading.Thread(target=reader, args=(dev, lambda d: (sys.stdout.write(d.decode(errors="replace")), sys.stdout.flush()), stop), daemon=True)
            t.start()
            print("Verbunden. Befehle eingeben (z. B. 'hw ver'), Strg+C zum Beenden.")
            try:
                for line in sys.stdin:
                    dev.write(EP_OUT, line.rstrip("\n").encode() + b"\n")
            except KeyboardInterrupt:
                a.repeat = False
            stop.set()
        except Exception as e:
            globs.master = closeF(globs.master)
            globs.slave = closeF(globs.slave)
            print(e)
            try:
                dev.reset()
            except:
                pass
            
        time.sleep(1)
        if not a.repeat:
            break

        
if __name__ == "__main__":
    main()
