def add_active_user(admin, login, name):
    user_id = admin.save_user(login, name)
    admin.set_user_restricted(user_id, False)
    return user_id
