import sqlite3
import os

# Connect to the database
db_path = os.path.join('instance', 'cell_vault.db')
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

print('Checking and fixing admin permissions for user ID 1...')

# Check if user exists and their admin status
cursor.execute('SELECT id, username, email, role, is_admin FROM user WHERE id=1')
user = cursor.fetchone()
if not user:
    print('User ID 1 not found!')
    conn.close()
    exit(1)

print(f'User ID 1: {user}')

# Check if there's a manage_permissions permission
cursor.execute("SELECT * FROM permission WHERE name='manage_permissions' OR name='manage_teams'")
permission = cursor.fetchone()

if not permission:
    print('\nNo manage_permissions or manage_teams permission found. Creating it...')
    # Get admin role ID
    cursor.execute("SELECT id FROM role WHERE name='admin'")
    admin_role = cursor.fetchone()
    
    if not admin_role:
        print('Admin role not found!')
        conn.close()
        exit(1)
    
    admin_role_id = admin_role[0]
    
    # Create the permission
    cursor.execute(
        'INSERT INTO permission (name, description, role_id, created_at) VALUES (?, ?, ?, datetime("now"))',
        ('manage_permissions', 'Can manage user permissions', admin_role_id)
    )
    
    # Get the new permission ID
    cursor.execute("SELECT id FROM permission WHERE name='manage_permissions'")
    new_permission = cursor.fetchone()
    permission_id = new_permission[0]
    
    print(f'Created manage_permissions permission with ID {permission_id}')
else:
    permission_id = permission[0]
    print(f'\nFound permission: {permission}')

# Check if user has this permission
cursor.execute('SELECT * FROM user_permission WHERE user_id=1 AND permission_id=?', (permission_id,))
user_permission = cursor.fetchone()

if not user_permission:
    print('\nUser ID 1 does not have the manage_permissions permission. Adding it...')
    
    # Get user's workspace ID
    cursor.execute('SELECT workspace_id FROM workspace_member WHERE user_id=1')
    workspace = cursor.fetchone()
    
    if not workspace:
        print('No workspace found for user ID 1!')
        conn.close()
        exit(1)
    
    workspace_id = workspace[0]
    
    # Add the permission
    cursor.execute(
        'INSERT INTO user_permission (user_id, permission_id, workspace_id, is_enabled, created_at, updated_at) VALUES (?, ?, ?, 1, datetime("now"), datetime("now"))',
        (1, permission_id, workspace_id)
    )
    
    print(f'Added manage_permissions permission for user ID 1 in workspace {workspace_id}')
else:
    print(f'\nUser ID 1 already has the permission: {user_permission}')

# Check if there's a manage_teams permission
cursor.execute("SELECT * FROM permission WHERE name='manage_teams'")
permission = cursor.fetchone()

if not permission:
    print('\nNo manage_teams permission found. Creating it...')
    # Get admin role ID
    cursor.execute("SELECT id FROM role WHERE name='admin'")
    admin_role = cursor.fetchone()
    admin_role_id = admin_role[0]
    
    # Create the permission
    cursor.execute(
        'INSERT INTO permission (name, description, role_id, created_at) VALUES (?, ?, ?, datetime("now"))',
        ('manage_teams', 'Can manage teams and members', admin_role_id)
    )
    
    # Get the new permission ID
    cursor.execute("SELECT id FROM permission WHERE name='manage_teams'")
    new_permission = cursor.fetchone()
    permission_id = new_permission[0]
    
    print(f'Created manage_teams permission with ID {permission_id}')
    
    # Get user's workspace ID
    cursor.execute('SELECT workspace_id FROM workspace_member WHERE user_id=1')
    workspace = cursor.fetchone()
    workspace_id = workspace[0]
    
    # Add the permission
    cursor.execute(
        'INSERT INTO user_permission (user_id, permission_id, workspace_id, is_enabled, created_at, updated_at) VALUES (?, ?, ?, 1, datetime("now"), datetime("now"))',
        (1, permission_id, workspace_id)
    )
    
    print(f'Added manage_teams permission for user ID 1 in workspace {workspace_id}')
else:
    permission_id = permission[0]
    print(f'\nFound manage_teams permission: {permission}')
    
    # Check if user has this permission
    cursor.execute('SELECT * FROM user_permission WHERE user_id=1 AND permission_id=?', (permission_id,))
    user_permission = cursor.fetchone()
    
    if not user_permission:
        print('\nUser ID 1 does not have the manage_teams permission. Adding it...')
        
        # Get user's workspace ID
        cursor.execute('SELECT workspace_id FROM workspace_member WHERE user_id=1')
        workspace = cursor.fetchone()
        workspace_id = workspace[0]
        
        # Add the permission
        cursor.execute(
            'INSERT INTO user_permission (user_id, permission_id, workspace_id, is_enabled, created_at, updated_at) VALUES (?, ?, ?, 1, datetime("now"), datetime("now"))',
            (1, permission_id, workspace_id)
        )
        
        print(f'Added manage_teams permission for user ID 1 in workspace {workspace_id}')
    else:
        print(f'\nUser ID 1 already has the manage_teams permission: {user_permission}')

# Set is_admin flag to True for user ID 1 if not already set
cursor.execute('UPDATE user SET is_admin = 1 WHERE id = 1 AND (is_admin IS NULL OR is_admin = 0)')

# Commit changes
conn.commit()
print('\nChanges committed to database.')

# Verify changes
cursor.execute('SELECT id, username, email, role, is_admin FROM user WHERE id=1')
user = cursor.fetchone()
print(f'\nUpdated User ID 1: {user}')

# Close the connection
conn.close()
print('\nDone! User ID 1 should now have admin privileges and permission management access.')