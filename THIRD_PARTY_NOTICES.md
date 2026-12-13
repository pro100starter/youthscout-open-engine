# Third-party notices and provenance

No third-party captured Telegram/Google Forms HTML, real source-message corpus,
XLSX rule workbooks, vendor tree, production snapshots or dependencies copied from
a virtual environment are intentionally included in the curated source release.
Tests and sample inputs are authored synthetic material. The upstream Python code
itself is derived from YouthScout; rights-holder confirmation remains required.

## Direct runtime dependencies

The following license labels were inspected in installed distribution metadata;
this is an inventory, not legal advice or a blanket relicensing grant:

- beautifulsoup4: MIT
- openpyxl: MIT
- pypdf: BSD-3-Clause
- PyYAML: MIT
- requests: Apache-2.0
- python-dateutil: BSD / Apache-2.0 dual-license metadata

Their licenses continue to apply to their own distributions. Python and the
standard library also have their own licensing terms. The environment is resolved
by uv.lock; runtime and development SBOMs must be distinguished. Transitive
licenses include, for example, certifi's MPL-2.0 and six's MIT. Do not infer the
entire engine must be MPL from that dependency.

pytest and build/audit/SBOM tools are development dependencies, not runtime engine
requirements. No Hermes/OpenAI SDK or API credential is required by the package.
The generated SBOM and dependency-license inventory accompany verification.

Before distributing dependencies inside an image, bundled installer or other
combined artifact, include the required license texts/notices for those exact
resolved distributions. Do not treat this summary as a replacement for them.
