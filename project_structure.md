# Cell Vault Project Reorganization Plan

## Current Structure Issues
- All routes are in the main app.py file or scattered across different route files
- Models are split across multiple files but not organized in a package
- Configuration is embedded in app.py
- No clear separation of concerns

## Proposed Structure

```
cell_vault/
├── app.py                  # Application entry point
├── config.py               # Configuration settings
├── requirements.txt        # Project dependencies
├── README.md               # Project documentation
├── .env                    # Environment variables (already exists)
├── instance/               # Instance-specific data (already exists)
│   └── cell_vault.db       # SQLite database
├── migrations/             # Database migrations (already exists)
├── cell_vault/             # Application package
│   ├── __init__.py         # Package initialization, app factory
│   ├── extensions.py       # Flask extensions initialization
│   ├── models/             # Database models
│   │   ├── __init__.py
│   │   ├── user.py         # User models
│   │   ├── cell_line.py    # Cell line models
│   │   ├── team.py         # Team models
│   │   ├── subscription.py # Subscription models
│   │   ├── workspace.py    # Workspace models
│   │   ├── culture.py      # Culture models
│   │   └── shared.py       # Shared models
│   ├── routes/             # Route blueprints
│   │   ├── __init__.py
│   │   ├── main.py         # Main routes
│   │   ├── auth.py         # Authentication routes
│   │   ├── cell_line.py    # Cell line routes
│   │   ├── batch.py        # Batch routes
│   │   ├── storage.py      # Storage routes
│   │   ├── document.py     # Document routes
│   │   ├── team.py         # Team routes
│   │   ├── subscription.py # Subscription routes
│   │   ├── culture.py      # Culture routes
│   │   └── shared.py       # Shared routes
│   ├── forms/              # Form classes
│   │   ├── __init__.py
│   │   ├── auth.py         # Authentication forms
│   │   ├── cell_line.py    # Cell line forms
│   │   ├── batch.py        # Batch forms
│   │   ├── storage.py      # Storage forms
│   │   ├── document.py     # Document forms
│   │   └── team.py         # Team forms
│   ├── utils/              # Utility functions
│   │   ├── __init__.py
│   │   ├── email.py        # Email utilities
│   │   ├── security.py     # Security utilities
│   │   └── helpers.py      # Helper functions
│   ├── static/             # Static files (already exists)
│   │   ├── css/
│   │   ├── js/
│   │   ├── images/
│   │   └── uploads/
│   └── templates/          # HTML templates (already exists)
└── tests/                  # Test suite
    ├── __init__.py
    ├── conftest.py         # Test configuration
    ├── test_models.py      # Model tests
    └── test_routes.py      # Route tests
```

## Implementation Strategy

1. Create the package structure
2. Move models into the models package
3. Move routes into the routes package
4. Move forms into the forms package
5. Move utilities into the utils package
6. Create a new app.py that uses the application factory pattern
7. Create a config.py file for configuration settings
8. Update imports in all files
9. Test the application to ensure everything works

## Benefits

- Better organization and maintainability
- Clearer separation of concerns
- Easier to understand and navigate
- More scalable architecture
- Follows Flask best practices
- Easier to test
- Better for collaboration