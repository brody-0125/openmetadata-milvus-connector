# Release the connector

The package version is in `pyproject.toml`. A pull request or a default
manual run of **Build and check Python distributions** builds the sdist and
wheel, checks metadata with Twine, and tests the built wheel on Python 3.11
and 3.12. These runs do not publish. They use offline protocol doubles, not
live Milvus or OpenMetadata services. The optional OpenMetadata SDK tests
run only in an environment with the compatible ingestion SDK; see
[Validation](docs/validation.md).

For a separate Python 3.12 SDK smoke test, use the installed wheel and
`openmetadata-ingestion==2.0.5.1`. A clean installation of that SDK may need
an explicit `pytz` install to import the SDK. That is a worker/test dependency,
not a standalone connector requirement. From the checkout, run
`python -m unittest -q tests.test_workflow_sdk`. These tests use SDK types
and local doubles, not live catalog writes.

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

1. Review a build-only run and approve the exact commit on `main`. Following
   the repository's PR workflow, prepare the desired version before tagging.
2. Create the matching GitHub release tag, such as `v0.1.0`. In **Actions →
   Build and check Python distributions → Run workflow**, select that tag
   under **Tags**, then check **Publish the selected release tag to PyPI**.
   A branch, a different version tag, or a commit outside `main` cannot publish.
3. After the publish job succeeds, verify both files on the PyPI project
   page and install the exact version in a clean environment:

   ~~~sh
   python -m pip install openmetadata-milvus-connector==0.1.0
   om-milvus --help
   ~~~

If PyPI returns `invalid-publisher`, compare the five values above with the
active **PyPI** (not TestPyPI) publisher. After correcting the configuration,
rerun the failed publish job on the original tag. Do not move the tag or try
to replace previously uploaded files.
