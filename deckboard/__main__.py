# ======================================================================================================================
#      File:  /deckboard/__main__.py
#   Project:  Deck Board
#    Author:  Jared Julien <jaredjulien@exsystems.net>
# Copyright:  (c) 2026 Jared Julien, eX Systems
# ---------------------------------------------------------------------------------------------------------------------
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
# rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
# Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
# WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS
# OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
# OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
# ----------------------------------------------------------------------------------------------------------------------
"""Main application entry point."""

# ======================================================================================================================
# Imports
# ----------------------------------------------------------------------------------------------------------------------
import os
import time
import yaml
import threading
from PIL import Image, ImageDraw, ImageFont
from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.ImageHelpers import PILHelper
import pygame

class StreamDeckSoundBoard:
    def __init__(self, config_path):
        # 1. Load Configuration
        with open(config_path, 'r') as f:
            self.config = yaml.safe_load(f)

        self.pages = self.config.get('pages', [])
        self.current_page = 0
        self.volume = 0.7  # 0.0 to 1.0

        # 2. State & Caching
        self.deck = None
        self.image_cache = {}
        self.sound_cache = {}
        self.active_playback = {}  # Tracks playing sounds for progress bars
        self.running = True
        self.render_lock = threading.Lock() # Prevents USB collision when updating images

        # 3. Initialize Pygame Audio Mixer
        pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=512)
        pygame.mixer.set_num_channels(32) # Allow up to 32 stacked sounds

    def start(self):
        streamdecks = DeviceManager().enumerate()
        if not streamdecks:
            print("No Stream Deck found. Please ensure it is plugged in.")
            return

        self.deck = streamdecks[0]
        self.deck.open()
        self.deck.reset()
        self.deck.set_brightness(80)
        self.deck.set_key_callback(self.key_change_callback)

        print(f"Connected to {self.deck.deck_type()}!")

        self.update_page_display()

        # Start background thread for progress bar animation
        progress_thread = threading.Thread(target=self._progress_updater, daemon=True)
        progress_thread.start()

        try:
            print("Soundboard running. Press Ctrl+C to exit.")
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            self.running = False
            self.deck.reset()
            self.deck.close()
            pygame.mixer.quit()

    # --- INPUT HANDLING ---

    def key_change_callback(self, deck, key, state):
        # We only care about key down events (state = True)
        if not state:
            return

        # Bottom row controls (Keys 10 to 14)
        if key == 10:   # Prev Page
            self.current_page = max(0, self.current_page - 1)
            self.update_page_display()
        elif key == 11: # Next Page
            self.current_page = min(len(self.pages) - 1, self.current_page + 1)
            self.update_page_display()
        elif key == 12: # Stop All
            pygame.mixer.stop()
            self.active_playback.clear()
            self.update_page_display()
        elif key == 13: # Vol Down
            self.set_volume(max(0.0, self.volume - 0.1))
        elif key == 14: # Vol Up
            self.set_volume(min(1.0, self.volume + 0.1))

        # Top two rows (Keys 0 to 9) - Sound Buttons
        elif key < 10:
            self.play_sound(key)

    def set_volume(self, vol):
        self.volume = vol
        for i in range(pygame.mixer.get_num_channels()):
            pygame.mixer.Channel(i).set_volume(self.volume)
        print(f"Volume: {int(self.volume * 100)}%")

    def play_sound(self, key_index):
        page_data = self.pages[self.current_page]
        buttons = page_data.get('buttons', [])

        if key_index >= len(buttons):
            return # Empty button slot

        btn_config = buttons[key_index]
        track_path = btn_config.get('track')

        if not track_path or not os.path.exists(track_path):
            print(f"Track not found: {track_path}")
            return

        # Load sound into cache if not already there
        if track_path not in self.sound_cache:
            self.sound_cache[track_path] = pygame.mixer.Sound(track_path)

        sound = self.sound_cache[track_path]

        # Restart if already playing on this button
        if key_index in self.active_playback:
            self.active_playback[key_index]['channel'].stop()

        # Find available channel and play
        channel = pygame.mixer.find_channel()
        if channel:
            channel.set_volume(self.volume)
            channel.play(sound)

            self.active_playback[key_index] = {
                'channel': channel,
                'start_time': time.time(),
                'duration': sound.get_length()
            }

    # --- RENDERING & UI ---

    def update_page_display(self):
        """Redraws the entire deck for the current page."""
        for key in range(15):
            self.render_and_update_key(key)

    def render_and_update_key(self, key_index, progress=0.0):
        """Generates the image for a single key and pushes it to the deck."""
        with self.render_lock:
            if key_index >= 10:
                image = self.generate_control_image(key_index)
            else:
                image = self.generate_sound_image(key_index, progress)

            if image:
                deck_image = PILHelper.to_native_format(self.deck, image)
                self.deck.set_key_image(key_index, deck_image)

    def generate_control_image(self, key_index):
        """Generates the static images for the bottom row controls."""
        image = PILHelper.create_image(self.deck)
        draw = ImageDraw.Draw(image)

        controls = {
            10: ("< Prev", "#333333"),
            11: ("Next >", "#333333"),
            12: ("STOP", "#880000"),
            13: ("Vol -", "#444400"),
            14: ("Vol +", "#444400")
        }

        label, color = controls.get(key_index, ("", "black"))
        draw.rectangle((0, 0, image.width, image.height), fill=color)

        # Simple centered text
        text_bbox = draw.textbbox((0, 0), label)
        text_w, text_h = text_bbox[2] - text_bbox[0], text_bbox[3] - text_bbox[1]
        draw.text(((image.width - text_w) / 2, (image.height - text_h) / 2), label, fill="white")

        return image

    def generate_sound_image(self, key_index, progress):
        """Generates the layered image for a sound button."""
        image = PILHelper.create_image(self.deck).convert("RGBA")
        page_data = self.pages[self.current_page]
        buttons = page_data.get('buttons', [])

        # 1. Base Layer (Page Background Color/Image)
        if 'background' in page_data:
            image.paste(Image.new("RGBA", image.size, page_data['background']))
        elif 'image' in page_data:
            page_img = self._get_cached_image(page_data['image'], image.size)
            if page_img: image.paste(page_img)

        # 2. Button Layer (Overrides Base)
        if key_index < len(buttons):
            btn_config = buttons[key_index]

            if 'color' in btn_config:
                image.paste(Image.new("RGBA", image.size, btn_config['color']))
            if 'image' in btn_config:
                btn_img = self._get_cached_image(btn_config['image'], image.size)
                if btn_img: image.alpha_composite(btn_img)

            # 3. Label Layer
            if 'label' in btn_config:
                draw = ImageDraw.Draw(image)
                label = btn_config['label']
                # Text with a slight drop shadow for readability
                draw.text((6, image.height - 20), label, fill="black")
                draw.text((5, image.height - 21), label, fill="white")

        # 4. Progress Bar Overlay (Semi-transparent)
        if progress > 0:
            overlay = Image.new('RGBA', image.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            bar_height = int(image.height * progress)
            # Draw semi-transparent green bar rising from the bottom
            draw.rectangle(
                [(0, image.height - bar_height), (image.width, image.height)],
                fill=(0, 255, 0, 100) # 100 out of 255 alpha for transparency
            )
            image = Image.alpha_composite(image, overlay)

        return image.convert("RGB")

    def _get_cached_image(self, path, size):
        """Loads and resizes an image, maintaining an in-memory cache for speed."""
        cache_key = f"{path}_{size[0]}x{size[1]}"
        if cache_key not in self.image_cache:
            if os.path.exists(path):
                img = Image.open(path).convert("RGBA")
                img = img.resize(size, Image.Resampling.LANCZOS)
                self.image_cache[cache_key] = img
            else:
                return None
        return self.image_cache[cache_key]

    # --- ANIMATION LOOP ---

    def _progress_updater(self):
        """Runs continuously in background, updating keys that are playing."""
        while self.running:
            keys_to_remove = []

            for key_index, data in self.active_playback.items():
                channel = data['channel']

                if not channel.get_busy():
                    # Sound finished playing naturally
                    keys_to_remove.append(key_index)
                    self.render_and_update_key(key_index, progress=0.0)
                else:
                    # Calculate progress and redraw
                    elapsed = time.time() - data['start_time']
                    progress = min(1.0, elapsed / data['duration'])
                    self.render_and_update_key(key_index, progress)

            for key in keys_to_remove:
                del self.active_playback[key]

            time.sleep(0.05) # ~20 FPS for the progress bar

if __name__ == "__main__":
    # Ensure you have your YAML file created in the same directory
    board = StreamDeckSoundBoard("config.yaml")
    board.start()



# End of File
