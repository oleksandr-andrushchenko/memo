"""Share only the production bootstrap across local development worktrees."""

def link_production_env(source, target):
    """Keep production settings authoritative in the main checkout."""
    shared = (source / '.env.prod').resolve()
    destination = target / '.env.prod'
    if destination.is_symlink():
        if destination.resolve() != shared:
            raise ValueError('Existing .env.prod link points at a different production configuration')
        return
    if destination.exists():
        if not destination.is_file() or not shared.is_file() or destination.read_bytes() != shared.read_bytes():
            raise ValueError('A different .env.prod exists in this worktree; reconcile it with the main file first')
        destination.unlink()
    destination.symlink_to(shared)


def configure_worktree_production(source, target):
    """Install shared-config support, including when HEAD predates this tooling."""
    link_production_env(source, target)
