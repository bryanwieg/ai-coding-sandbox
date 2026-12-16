"""Go in the agent image: no network is needed, as the test module has no
dependencies. The project lives in noexec /tmp like any source; only Go's own
build directories, in the cache volume, need exec."""

import pytest

from conftest import CACHE, in_container

pytestmark = [pytest.mark.docker, pytest.mark.timeout(600)]

BUILD = r"""set -eu
cd "$(mktemp -d)"
go mod init example.test/hello >/dev/null 2>&1
cat > hello.go <<'GO'
package main

// int answer(void) { return 42; }
import "C"

import "fmt"

func Greeting() string { return fmt.Sprintf("hello %d", int(C.answer())) }

func main() { fmt.Println(Greeting()) }
GO
cat > hello_test.go <<'GO'
package main

import "testing"

func TestGreeting(t *testing.T) {
	if Greeting() != "hello 42" {
		t.Fatal("unexpected greeting")
	}
}
GO
test -z "$(gofmt -l .)"
go vet ./...
go test -race ./... >/dev/null
test "$(go run .)" = 'hello 42'
go install .
test "$(command -v hello)" = /cache/go/bin/hello
test "$(hello)" = 'hello 42'
printf '%s\n' "$PATH" "$GOPATH"
mkdir plain
printf 'package plain\n\nfunc Broken() int { return "no" }\n' > plain/broken.go
gopls check plain/broken.go
"""


def test_go_builds_tests_installs_and_checks(agent_image):
    result = in_container(agent_image, BUILD, CACHE)
    assert result.returncode == 0, result.stderr
    path, gopath, *gopls = result.stdout.splitlines()
    # Installed binaries come after the image's tools on PATH.
    assert path.split(":")[-1] == f"{gopath}/bin"
    assert path.split(":").count(f"{gopath}/bin") == 1
    # gopls checks a plain package (no cgo) of the module offline.
    assert any("broken.go:3" in line for line in gopls), result.stdout
