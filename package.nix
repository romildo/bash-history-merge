{
  lib,
  stdenvNoCC,
  python3,
  bashInteractive,
  util-linux,
}:

stdenvNoCC.mkDerivation {
  pname = "bash-history-merge";
  version = "0.1.0-dev";

  # Reference only the scripts and license.
  dontUnpack = true;
  dontBuild = true;
  doCheck = true;

  checkPhase = ''
    runHook preCheck
    cp ${./bash-history-merge.py} bash-history-merge.py
    cp ${./test-bash-history-merge.py} test-bash-history-merge.py
    export PATH="${lib.makeBinPath [ bashInteractive util-linux ]}:$PATH"
    ${python3}/bin/python3 test-bash-history-merge.py
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    program="$out/bin/bash-history-merge"
    install -Dm755 ${./bash-history-merge.py} "$program"
    substituteInPlace "$program" \
      --replace-fail '#!/usr/bin/env python3' '#!${python3}/bin/python3'
    mkdir -p "$out/share/bash-history-merge"
    PATH="${lib.makeBinPath [ util-linux ]}:$PATH" "$program" bash-init \
      > "$out/share/bash-history-merge/init.bash"
    ${bashInteractive}/bin/bash -n "$out/share/bash-history-merge/init.bash"
    install -Dm644 ${./LICENSE} "$out/share/doc/bash-history-merge/LICENSE"
    runHook postInstall
  '';

  meta = {
    description = "Recover and compact timestamped Bash history on Linux";
    homepage = "https://github.com/romildo/bash-history-merge";
    license = lib.licenses.mit;
    mainProgram = "bash-history-merge";
    platforms = lib.platforms.linux;
  };
}
