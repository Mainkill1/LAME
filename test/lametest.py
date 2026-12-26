#!/usr/bin/env python3
#
# Compare the output of two LAME builds, or of one build against stored
# reference output, over every option line of an options file.
#
# Part of the LAME distribution.  No warranty; see COPYING.

import getopt
import os
import shlex
import shutil
import subprocess
import sys
import tempfile


def usage(mesg):
    print(mesg + os.linesep)

    print("Usage:" + os.linesep)

    print("Mode 1. Compare output of 'lame1' and 'lame2':")
    print("./lametest.py [options] options_file input.wav lame1 lame2" + os.linesep)

    print("Mode 2. Compare output of lame1 with reference solutions:")
    print("./lametest.py [options] options_file input.wav lame1" + os.linesep)

    print("Mode 3. Generate reference solutions using lame1:")
    print("./lametest.py -m options_file input.wav lame1" + os.linesep)

    print("options:")
    print("   -w   convert mp3's to wav's before comparison")

    sys.exit(2)


def run(argv, output_file):
    """Publish fresh output only after a successful encode or decode."""
    try:
        directory = os.path.dirname(os.path.abspath(output_file))
        with tempfile.TemporaryDirectory(dir=directory) as work:
            target = os.path.join(work, "out" + os.path.splitext(output_file)[1])
            status = subprocess.call(argv + [target])
            if status != 0:
                print("%s exited %d producing %s" % (argv[0], status, output_file))
                return False
            if os.path.getsize(target) == 0:
                print("Empty output for " + output_file)
                return False
            os.replace(target, output_file)
            return True
    except OSError as err:
        print("Cannot produce %s: %s" % (output_file, err))
        return False


def fdiff(name1, name2):
    """Return the number of differing bytes and the larger file size."""
    diff = size = 0
    try:
        with open(name1, "rb") as first, open(name2, "rb") as second:
            while True:
                a = first.read(65536)
                b = second.read(65536)
                if not a and not b:
                    return diff, size
                size += max(len(a), len(b))
                if a != b:
                    diff += abs(len(a) - len(b))
                    diff += sum(x != y for x, y in zip(a, b))
    except OSError as err:
        print(err)
        return -1, 0


def compare(name1, name2, decoder):
    """Compare two encoded files, decoding them first when decoder is set.

    Returns 1 when they are identical, 0 otherwise.
    """
    if decoder:
        print("converting mp3 to wav for comparison...")
        for name in (name1, name2):
            if not run([decoder, "--quiet", "--mp3input", "--decode", name], name + ".wav"):
                return 0
        name1 = name1 + ".wav"
        name2 = name2 + ".wav"

    diff, size = fdiff(name1, name2)
    if diff == 0:
        print("output identical:  diff=%i  total=%i" % (diff, size))
        return 1
    if diff > 0:
        print("output different: diff=%i  total=%i  %2.0f%%"
              % (diff, size, 100 * float(diff) / size))
        return 0

    print("Error comparing files:")
    print("File 1: " + name1)
    print("File 2: " + name2)
    return 0


def encode(lame, options, input_file, output_file):
    """Encode input_file to output_file, replacing any previous output."""
    argv = [lame, "--quiet"] + shlex.split(options) + [input_file]
    print(" ".join(argv + [output_file]))
    return run(argv, output_file)


def main():
    try:
        optlist, args = getopt.getopt(sys.argv[1:], "wm")
    except getopt.error as val:
        usage("ERROR: " + str(val))

    decode = False
    make_ref = False
    for opt in optlist:
        if opt[0] == "-w":
            decode = True
        elif opt[0] == "-m":
            make_ref = True
            print(os.linesep + "Generating reference output")

    if len(args) < 3:
        usage("Not enough arguments.")
    if len(args) > 4:
        usage("Too many arguments.")

    if make_ref and len(args) != 3:
        usage("Too many arguments for -m mode.")

    options_file = os.path.normpath(os.path.expanduser(args[0]))
    input_file = os.path.normpath(os.path.expanduser(args[1]))
    lame1 = os.path.expanduser(args[2])
    lame2 = os.path.expanduser(args[3]) if len(args) == 4 else None

    if not os.access(options_file, os.R_OK):
        usage(options_file + " not readable")
    if not os.access(input_file, os.R_OK):
        usage(input_file + " not readable")
    if not shutil.which(lame1):
        usage(lame1 + " is not executable")
    if lame2 is not None and not shutil.which(lame2):
        usage(lame2 + " is not executable")

    # Decoding back to wav uses the encoder under test, so that the comparison
    # does not depend on whichever lame happens to be installed.
    decoder = lame1 if decode else None

    basename = os.path.splitext(input_file)[0] + "." + os.path.basename(options_file)

    num_ok = 0
    n = 0
    with open(options_file) as f:
        for line in f:
            line = line.rstrip()
            if not line:
                continue
            n += 1
            name1 = "%s.%d.mp3" % (basename, n)
            name2 = "%s.%dref.mp3" % (basename, n)

            print()
            if lame2 is None and not make_ref:
                print("executable:      ", lame1)
                print("options:         ", line)
                print("input:           ", input_file)
                print("reference output:", name2)
                if encode(lame1, line, input_file, name1):
                    num_ok += compare(name1, name2, decoder)
            elif make_ref:
                print("executable: ", lame1)
                print("options:    ", line)
                print("input:      ", input_file)
                print("output:     ", name2)
                num_ok += encode(lame1, line, input_file, name2)
            else:
                print("executable:  ", lame1)
                print("executable2: ", lame2)
                print("options:     ", line)
                print("input:       ", input_file)
                # A two-build comparison must leave the stored reference alone.
                name2 = "%s.%dother.mp3" % (basename, n)
                if (encode(lame1, line, input_file, name1)
                        and encode(lame2, line, input_file, name2)):
                    num_ok += compare(name1, name2, decoder)

    if not n:
        print("No tests in " + options_file)
        return 1
    if not make_ref:
        print(os.linesep + "Number of tests which passed: ", num_ok)
        print("Number of tests which failed: ", n - num_ok)
    return 0 if num_ok == n else 1


if __name__ == "__main__":
    sys.exit(main())
