# WALL-E

AI assistant for Frappe v15 and v16. It works with ERPNext and any other installed app, reads
data as the signed-in user, and changes data only after that user clicks Confirm on a card.

Set it up in WALL-E Settings (`/app/wall-e-settings`), then open `/app/wall-e`. Test with a real
user, because Administrator can't use it.

Tests, for a throwaway site with `allow_tests` set only, because they change users and settings:

    bench --site TEST_SITE execute wall_e.tests.test_wall_e.run
    bench --site TEST_SITE execute wall_e.tests.sweep.run
