#!/bin/sh
# Exercise the PE export check without requiring a cross compiler.
# Part of the LAME distribution.  No warranty; see COPYING.

set -eu
if command -v dumpbin >/dev/null 2>&1; then
	echo "dumpbin takes precedence over objdump"
	exit 77
fi
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
export PATH="$work:$PATH"
cat >"$work/objdump" <<'EOF'
#!/bin/sh
test "$1" = -p || exit 1
cat "$2"
EOF
chmod +x "$work/objdump"
printf 'lame_init\nlame_close\n' >"$work/libmp3lame.sym"
printf 'EXPORTS\nlame_init @1\nlame_close @2\n' >"$work/lame.def"

check_exports() {
	sh "$abs_top_srcdir/maintainer/abicheck.sh" -b "$work" -i "$work" >"$work/log"
}

dll=$work/libmp3lame-0.dll
for format in old gnu llvm; do
	case $format in
		old)
			printf '[Ordinal/Name Pointer] Table\n\t[   0] lame_init\n\t[   1] lame_close\n'
			;;
		gnu)
			# The address table also has bracketed indices but no symbol names.
			printf '\t[   0] +base[   1] 00001000 Export RVA\n\n'
			printf '[Ordinal/Name Pointer] Table -- Ordinal Base 1\n'
			printf '\t       Ordinal  Hint Name\n'
			printf '\t[   0] +base[   1]  0000 lame_init\n'
			printf '\t[   1] +base[   2]  0001 lame_close\n'
			;;
		llvm)
			printf 'Export Table:\n Ordinal base: 1\n Ordinal  RVA  Name\n'
			printf '   1  0x1000  lame_init\n   2  0x2000  lame_close\n'
			;;
	esac >"$dll"
	check_exports
	grep -q 'PASS  2 symbols, matching lame.def' "$work/log" || { cat "$work/log"; exit 1; }
	sed 's/lame_close/lame_private/' "$dll" >"$work/bad"
	mv "$work/bad" "$dll"
	if check_exports; then
		echo "Accepted a broken export table in $format format"
		exit 1
	fi
	grep -q 'exported but not in the contract: lame_private' "$work/log"
	grep -q 'in the contract but not exported: lame_close' "$work/log"
done
