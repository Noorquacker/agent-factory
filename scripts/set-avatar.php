<?php
// Usage (inside the app container, as www-data): php set-avatar.php <uid> <image-path>
// There is no occ command for avatars, so go through Nextcloud's avatar manager directly.
require '/var/www/html/lib/base.php';

[, $uid, $path] = $argv;
\OCP\Server::get(\OCP\IAvatarManager::class)->getAvatar($uid)->set(file_get_contents($path));
echo "avatar set for $uid\n";
