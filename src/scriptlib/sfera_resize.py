import os
import argparse
from PIL import Image


def resize_image(input_path, output_path, width, quality=None):
    """Resize image to given width while maintaining aspect ratio."""
    with Image.open(input_path) as img:
        ratio = width / img.width
        new_height = int(img.height * ratio)
        img = img.resize((width, new_height), Image.Resampling.LANCZOS)

        # Handle different formats and compression
        if output_path.lower().endswith((".jpg", ".jpeg")):
            # Convert transparent images to white background
            if img.mode in ("RGBA", "LA"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                background.paste(img, mask=img.getchannel("A"))
                img = background
            else:
                img = img.convert("RGB")

            img.save(output_path, quality=quality or 85, optimize=True)
        else:
            img.save(output_path)


def process_folder(folder_path, delete_originals=False):
    """Process all .png images in the folder."""
    for filename in os.listdir(folder_path):
        if filename.lower().endswith(".png") and not filename.endswith(("_high.png", "_medium.png", "_low.jpg")):
            filepath = os.path.join(folder_path, filename)
            base_name = os.path.splitext(filename)[0]

            high_path = os.path.join(folder_path, f"{base_name}_high.png")
            medium_path = os.path.join(folder_path, f"{base_name}_medium.png")
            low_path = os.path.join(folder_path, f"{base_name}_low.jpg")

            print(f"Processing {filename}...")

            resize_image(filepath, high_path, 4500)
            resize_image(filepath, medium_path, 800)
            resize_image(filepath, low_path, 500, quality=70)  # JPEG compression + white background

            if delete_originals:
                os.remove(filepath)
                print(f"Deleted original: {filename}")

    print("✅ Done!")


def main():
    parser = argparse.ArgumentParser(description="Create high, medium, and low variants of PNG images.")
    parser.add_argument("folder", help="Path to folder containing .png images")
    parser.add_argument("--delete", action="store_true", help="Delete original .png files after conversion")
    args = parser.parse_args()

    process_folder(args.folder, delete_originals=args.delete)


if __name__ == "__main__":
    main()
