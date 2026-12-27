"""Keep repository and packaged SQL migration copies byte-for-byte identical."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_MIGRATIONS = ROOT / 'migrations'
PACKAGE_MIGRATIONS = ROOT / 'src' / 'bankpropensity' / 'migrations'


def test_sql_migration_copies_are_identical_for_each_backend():
    for backend in ('sqlite', 'postgres'):
        repository_files = {
            path.name: path.read_bytes()
            for path in (REPOSITORY_MIGRATIONS / backend).glob('*.sql')
        }
        package_files = {
            path.name: path.read_bytes()
            for path in (PACKAGE_MIGRATIONS / backend).glob('*.sql')
        }
        assert repository_files == package_files, (
            f'{backend} migration sources differ between the repository and package tree'
        )
