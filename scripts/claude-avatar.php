<?php
// Draws Claude's avatar (scripts/claude-avatar.png): a cream starburst on terracotta. Needs php-gd.
// Regenerate: docker run --rm -v "$PWD/scripts:/s" nextcloud:stable php /s/claude-avatar.php /s/claude-avatar.png
$size = 512;
$img = imagecreatetruecolor($size, $size);
imagefill($img, 0, 0, imagecolorallocate($img, 0xD9, 0x77, 0x57));
$cream = imagecolorallocate($img, 0xFA, 0xF9, 0xF5);

$c = $size / 2;
$rays = 12;
imagesetthickness($img, 34);
for ($i = 0; $i < $rays; $i++) {
	$a = 2 * M_PI * $i / $rays;
	$len = $i % 2 ? 150 : 190;
	imageline($img, $c, $c, (int)($c + cos($a) * $len), (int)($c + sin($a) * $len), $cream);
}
imagefilledellipse($img, $c, $c, 90, 90, $cream);

imagepng($img, $argv[1]);
