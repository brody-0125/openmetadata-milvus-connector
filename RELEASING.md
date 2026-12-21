# Release the connector

The package version is in `pyproject.toml`. A pull request or a default
manual run of **Build and check Python distributions** builds the sdist and
wheel, checks metadata with Twine, and tests the built wheel on Python 3.11
and 3.12. These runs do not publish. They use offline protocol doubles, not
live Milvus or OpenMetadata services. Separate Python 3.12 jobs test the installed wheel with
`openmetadata-ingestion==2.0.5.1` and `==2.1.2.0`. Each fails if its SDK suite skips or a required
module is missing. The publish job depends on both SDK jobs as well as the standalone checks.
For a local run follow [the SDK and integration guide](docs/integration.md). The server tests
are opt-in and use disposable resources.


## Configure Trusted Publishing once

1. In this GitHub repository, create an environment named `pypi`. Limit
   deployment to matching release **tags**, for example `v*`, rather than
   branches. Configure approvals if appropriate for your repository.
2. In [PyPI Publishing](https://pypi.org/manage/account/publishing/), create a
   pending GitHub publisher for the first upload. Use project-level publishing
   if the project already exists in your account.

   | PyPI field | Value for this repository |
   | --- | --- |
   | PyPI project name | `openmetadata-milvus-connector` |
   | Owner | `brody-0125` |
   | Repository name | `openmetadata-milvus-connector` |
   | Workflow name | `package.yml` |
   | Environment name | `pypi` |

   Enter the workflow basename only, not the path or display name. Do not
   add a long-lived PyPI API token to GitHub.

## Publish deliberately

1. Open a release PR to update `pyproject.toml` and move the relevant
   `[Unreleased]` entries to a dated release in `CHANGELOG.md`.
2. Once CI passes and the PR merges, publish a stable GitHub Release with the
   matching `v<version>` tag on that exact commit. Use the dated changelog
   entry as the release notes. The workflow checks the tag, changelog and
   main ancestry before it can upload to PyPI. Drafts, prereleases, tags
   without a published release and ordinary PRs do not auto-publish.
3. After the publish job succeeds, verify both files on the PyPI project
   page and install the exact version in a clean environment:

   ~~~sh
   python -m pip install openmetadata-milvus-connector==0.2.2
   om-milvus --help
   ~~~

If automatic publication fails and no files have reached PyPI, you can
also run Actions against the same tag with **Publish** selected.

If PyPI returns `invalid-publisher`, compare the five values above with the
active **PyPI** (not TestPyPI) publisher. After correcting the configuration,
rerun the failed publish job on the original tag. Do not move the tag or try
to replace previously uploaded files.
