# Copyright 2026 file-corpus
# Distributed under the terms of the MIT License

EAPI=8

PYTHON_COMPAT=( python3_{12..13} )
inherit python-single-r1 systemd

DESCRIPTION="Corpus tools: build and verify test fixtures"
HOMEPAGE="https://example.org/corpus-tools"
SRC_URI="https://example.org/releases/v${PV}.tar -> ${P}.tar
	doc? ( https://example.org/releases/${PN}-docs-${PV}.tar.xz )"

LICENSE="MIT"
SLOT="0"
KEYWORDS="~amd64 ~arm64 -x86"
IUSE="+seccomp doc test"
RESTRICT="!test? ( test )"
REQUIRED_USE="${PYTHON_REQUIRED_USE}"

RDEPEND="${PYTHON_DEPS}
	seccomp? ( sys-libs/libseccomp )
	|| ( app-arch/zstd app-arch/xz-utils )"
DEPEND="${RDEPEND}"

src_install() {
	python_doscript corpus-verify
	newinitd "${FILESDIR}"/corpusd.initd corpusd
	insinto /etc/corpus
	newins - corpus.conf <<-EOF
		strict = true
	EOF
}
