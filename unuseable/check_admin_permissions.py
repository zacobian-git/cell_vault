import sqlite3
import os

# Connect to the database
db_path = os.path.join('instance', 'cell_vault.db')
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

print('Checking user ID 1 admin status and permissions...\n')

# Check if user exists and their admin status
cursor.execute('SELECT id, username, email, role, is_admin FROM user WHERE id=1')
user = cursor.fetchone()
if user:
    print(f'User ID 1: {user}\n')
else:
    print('User ID 1 not found!\n')

# Check roles table
try:
    cursor.execute('SELECT * FROM role')
    print('Available Roles:')
    roles = cursor.fetchall()
    for role in roles:
        print(role)
except sqlite3.OperationalError as e:
    print(f'Error querying roles: {e}')

# Check permissions table
try:
    cursor.execute('SELECT * FROM permission')
    print('\nAvailable Permissions:')
    perms = cursor.fetchall()
    for perm in perms:
        print(perm)
except sqlite3.OperationalError as e:
    print(f'\nError querying permissions: {e}')

# Check user permissions
try:
    cursor.execute('SELECT * FROM user_permission WHERE user_id=1')
    print('\nUser ID 1 Permissions:')
    user_perms = cursor.fetchall()
    if user_perms:
        for perm in user_perms:
            print(perm)
    else:
        print('No permissions found for User ID 1')
except sqlite3.OperationalError as e:
    print(f'\nError querying user_permission: {e}')
    try:
        cursor.execute('SELECT * FROM "UserPermission" WHERE user_id=1')
        print('\nUser ID 1 Permissions (from UserPermission table):')
        user_perms = cursor.fetchall()
        if user_perms:
            for perm in user_perms:
                print(perm)
        else:
            print('No permissions found for User ID 1 in UserPermission table')
    except sqlite3.OperationalError as e2:
        print(f'Error querying UserPermission: {e2}')

# Check workspace memberships
try:
    cursor.execute('SELECT * FROM workspace_member WHERE user_id=1')
    print('\nUser ID 1 Workspace Memberships:')
    memberships = cursor.fetchall()
    if memberships:
        for membership in memberships:
            print(membership)
    else:
        print('No workspace memberships found for User ID 1')
except sqlite3.OperationalError as e:
    print(f'\nError querying workspace_member: {e}')
    try:
        cursor.execute('SELECT * FROM "WorkspaceMember" WHERE user_id=1')
        print('\nUser ID 1 Workspace Memberships (from WorkspaceMember table):')
        memberships = cursor.fetchall()
        if memberships:
            for membership in memberships:
                print(membership)
        else:
            print('No workspace memberships found for User ID 1 in WorkspaceMember table')
    except sqlite3.OperationalError as e2:
        print(f'Error querying WorkspaceMember: {e2}')

# Close the connection
conn.close()