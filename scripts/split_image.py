#!/usr/bin/env python3
"""
Split composite images into individual sub-images.
Usage: python split_image.py input output [options]
"""

import os
import argparse
import sys
import tempfile
from dataclasses import dataclass
from PIL import Image, ImageOps
import numpy as np

# Supported input formats
INPUT_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tiff', '.gif'}


@dataclass
class _Slice:
    row: int
    col: int
    box: tuple
    output_path: str
    trim_info: str


@dataclass
class _SplitPlan:
    image_path: str
    output_dir: str
    output_format: str
    quality: int
    slices: list


def _has_transparency(img):
    return 'A' in img.getbands() or 'transparency' in img.info


def _load_image(image_path):
    """Load detached pixels in display orientation, preserving transparency."""
    with Image.open(image_path) as source:
        oriented = ImageOps.exif_transpose(source)
        with oriented:
            return oriented.convert('RGBA' if _has_transparency(oriented) else 'RGB')


def _white_background(img):
    """Make an RGB copy with transparent pixels composited onto white."""
    if not _has_transparency(img):
        return img.convert('RGB')
    with img.convert('RGBA') as rgba:
        background = Image.new('RGB', img.size, 'white')
        background.paste(rgba, mask=rgba.getchannel('A'))
        return background


def _canonical_path(path):
    return os.path.normcase(os.path.realpath(path))


def trim_white_border(img_array, brightness_threshold=250, white_ratio=0.85, max_trim=10, sides="tblr"):
    """
    Trim white borders from image edges.
    
    Args:
        sides: String containing which sides to trim:
               t=top, b=bottom, l=left, r=right
               e.g., "lr" = only left and right, "tblr" = all sides
    """
    height, width = img_array.shape[:2]
    
    def is_edge_white(pixels):
        brightness = np.mean(pixels, axis=-1)
        bright_pixel_ratio = np.mean(brightness > brightness_threshold)
        return bright_pixel_ratio >= white_ratio
    
    top = bottom = left = right = 0
    sides = sides.lower()
    
    # Top
    if 't' in sides:
        for i in range(min(max_trim, height // 4)):
            if is_edge_white(img_array[i, :, :]):
                top = i + 1
            else:
                break
    
    # Bottom
    if 'b' in sides:
        for i in range(min(max_trim, height // 4)):
            if is_edge_white(img_array[height - 1 - i, :, :]):
                bottom = i + 1
            else:
                break
    
    # Left
    if 'l' in sides:
        for i in range(min(max_trim, width // 4)):
            if is_edge_white(img_array[:, i, :]):
                left = i + 1
            else:
                break
    
    # Right
    if 'r' in sides:
        for i in range(min(max_trim, width // 4)):
            if is_edge_white(img_array[:, width - 1 - i, :]):
                right = i + 1
            else:
                break
    
    return top, bottom, left, right


def generate_output_filename(base_name, row, col, total_cols, suffix_template, suffix_list):
    """Generate output filename based on template or suffix list."""
    n = row * total_cols + col
    
    if suffix_list:
        if n >= len(suffix_list):
            raise ValueError("Not enough suffixes for all slices")
        suffix = suffix_list[n]
        return f"{base_name}{suffix}"
    
    return suffix_template.format(
        name=base_name,
        row=row,
        col=col,
        n=n,
        N=n + 1
    )


def save_image(img, output_path, output_format, quality=95, force=False):
    """Save exclusively by default, or atomically replace the output with force."""
    format_lower = output_format.lower().lstrip('.')
    format_name = Image.registered_extensions().get('.' + format_lower)
    if format_name is None:
        raise ValueError(f"Unsupported output format: {output_format}")
    options = {} if format_lower == 'png' else {'quality': quality}
    # Encode forced replacements beside the destination so failures preserve the old file.
    if force:
        output = tempfile.NamedTemporaryFile(
            mode='wb', dir=os.path.dirname(os.path.abspath(output_path)),
            prefix='.split-image-', suffix='.tmp', delete=False
        )
        write_path = output.name
    else:
        output = open(output_path, 'xb')
        write_path = output_path
    try:
        with output:
            if format_name == 'JPEG':
                with _white_background(img) as flattened:
                    flattened.save(output, format_name, **options)
            else:
                img.save(output, format_name, **options)
        if force:
            os.replace(write_path, output_path)
    except Exception:
        os.unlink(write_path)
        raise


def _plan_composite_image(image_path, output_dir, white_threshold=245,
                          min_size=50, min_gap=3, white_ratio=0.98,
                          trim=False, trim_max=10, trim_threshold=248,
                          trim_sides="tblr",
                          suffix_template="{name}_{row}_{col}",
                          suffix_list=None, output_format="jpg", quality=95):
    """Detect slices without writing files or retaining decoded images."""
    with _load_image(image_path) as img, _white_background(img) as detection_img:
        arr = np.array(detection_img)
    height, width = arr.shape[:2]
    
    def is_white_column(col):
        column_pixels = arr[:, col, :]
        pixel_is_white = np.all(column_pixels > white_threshold, axis=1)
        return np.mean(pixel_is_white) >= white_ratio
    
    def is_white_row(row):
        row_pixels = arr[row, :, :]
        pixel_is_white = np.all(row_pixels > white_threshold, axis=1)
        return np.mean(pixel_is_white) >= white_ratio
    
    def find_regions(axis_size, is_white_func):
        is_white = [is_white_func(i) for i in range(axis_size)]
        
        regions = []
        in_region = False
        start = 0
        
        for i in range(axis_size):
            if not is_white[i] and not in_region:
                start = i
                in_region = True
            elif is_white[i] and in_region:
                gap_end = i
                while gap_end < axis_size and is_white[gap_end]:
                    gap_end += 1
                
                if gap_end - i >= min_gap or gap_end == axis_size:
                    if i - start >= min_size:
                        regions.append((start, i))
                    in_region = False
        
        if in_region and axis_size - start >= min_size:
            regions.append((start, axis_size))
        
        return regions
    
    h_regions = find_regions(width, is_white_column)
    v_regions = find_regions(height, is_white_row)
    
    if not v_regions:
        v_regions = [(0, height)]
    if not h_regions:
        h_regions = [(0, width)]
    
    print(f"  Detected {len(h_regions)} cols x {len(v_regions)} rows")
    
    total_images = len(h_regions) * len(v_regions)
    if suffix_list and len(suffix_list) < total_images:
        raise ValueError(
            f"Suffix list ({len(suffix_list)}) is shorter than slices ({total_images}): {image_path}"
        )
    
    base_name = os.path.splitext(os.path.basename(image_path))[0]
    output_ext = f".{output_format.lower().lstrip('.')}"
    
    slices = []
    for vi, (y1, y2) in enumerate(v_regions):
        for hi, (x1, x2) in enumerate(h_regions):
            crop_x1, crop_y1, crop_x2, crop_y2 = x1, y1, x2, y2
            
            if trim:
                sub_arr = arr[y1:y2, x1:x2, :]
                top, bottom, left, right = trim_white_border(
                    sub_arr, 
                    brightness_threshold=trim_threshold,
                    white_ratio=0.80,
                    max_trim=trim_max,
                    sides=trim_sides
                )
                crop_x1 += left
                crop_x2 -= right
                crop_y1 += top
                crop_y2 -= bottom
                
                trim_info = ""
                if any([top, bottom, left, right]):
                    trim_info = f" (trim: T{top} B{bottom} L{left} R{right})"
            else:
                trim_info = ""
            
            output_name = generate_output_filename(
                base_name, vi, hi, len(h_regions), 
                suffix_template, suffix_list
            )
            output_path = os.path.join(output_dir, output_name + output_ext)
            
            slices.append(_Slice(
                vi, hi, (crop_x1, crop_y1, crop_x2, crop_y2), output_path, trim_info
            ))

    return _SplitPlan(image_path, output_dir, output_format, quality, slices)


def _validate_output_paths(plans, force=False):
    """Check every destination in a batch before any output is written."""
    input_paths = {_canonical_path(plan.image_path) for plan in plans}
    seen = set()
    for plan in plans:
        for piece in plan.slices:
            path = _canonical_path(piece.output_path)
            if path in seen:
                raise ValueError(f"Duplicate output filename: {piece.output_path}")
            if force and path in input_paths:
                raise ValueError(f"Output would overwrite an input image: {piece.output_path}")
            if os.path.isdir(piece.output_path):
                raise IsADirectoryError(f"Output path is a directory: {piece.output_path}")
            if not force and os.path.lexists(piece.output_path):
                raise FileExistsError(
                    f"Output already exists: {piece.output_path} (use --force to overwrite)"
                )
            seen.add(path)


def _write_plan(plan, force=False):
    with _load_image(plan.image_path) as img:
        os.makedirs(plan.output_dir, exist_ok=True)
        for piece in plan.slices:
            with img.crop(piece.box) as cropped:
                save_image(cropped, piece.output_path, plan.output_format, plan.quality, force=force)
            x1, y1, x2, y2 = piece.box
            print(f"    [{piece.row},{piece.col}] {x2 - x1}x{y2 - y1}{piece.trim_info}"
                  f" -> {os.path.basename(piece.output_path)}")
    return len(plan.slices)


def split_composite_image(image_path, output_dir, white_threshold=245,
                          min_size=50, min_gap=3, white_ratio=0.98,
                          trim=False, trim_max=10, trim_threshold=248,
                          trim_sides="tblr",
                          suffix_template="{name}_{row}_{col}",
                          suffix_list=None, output_format="jpg", quality=95, force=False):
    """Validate output names, then split an image; force permits replacing outputs."""
    plan = _plan_composite_image(
        image_path, output_dir, white_threshold, min_size, min_gap, white_ratio,
        trim, trim_max, trim_threshold, trim_sides,
        suffix_template, suffix_list, output_format, quality
    )
    _validate_output_paths([plan], force=force)
    return _write_plan(plan, force=force)


def process_directory(input_dir, output_dir, recursive=False, force=False, **kwargs):
    """Plan the whole batch, excluding its output directory, before writing."""
    output_root = _canonical_path(output_dir)
    if _canonical_path(input_dir) == output_root:
        raise ValueError("Input and output directories must be different")

    plans = []
    walk = os.walk(input_dir) if recursive else [(input_dir, [], os.listdir(input_dir))]
    for root, dirs, files in walk:
        dirs[:] = sorted(d for d in dirs
                         if _canonical_path(os.path.join(root, d)) != output_root)
        rel_path = os.path.relpath(root, input_dir)
        current_output_dir = output_dir if rel_path == '.' else os.path.join(output_dir, rel_path)
        for filename in sorted(files):
            image_path = os.path.join(root, filename)
            if (os.path.splitext(filename)[1].lower() in INPUT_EXTENSIONS
                    and os.path.isfile(image_path)):
                print(f"Processing: {os.path.relpath(image_path, input_dir)}")
                plans.append(_plan_composite_image(image_path, current_output_dir, **kwargs))

    _validate_output_paths(plans, force=force)
    return sum(_write_plan(plan, force=force) for plan in plans)


def parse_suffix_list(suffix_str):
    """Parse suffix list string (comma or space separated)."""
    if not suffix_str:
        return None
    
    if ',' in suffix_str:
        return [s.strip() for s in suffix_str.split(',')]
    
    return suffix_str.split()


def main():
    parser = argparse.ArgumentParser(
        description='Split composite images into individual sub-images',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Naming Options (mutually exclusive):

  1. Suffix list --suffixes: specify suffix for each slice
     --suffixes="_a,_b,_c"           -> photo_a.jpg, photo_b.jpg, photo_c.jpg
     --suffixes="-foo,-bar,-baz"     -> photo-foo.jpg, photo-bar.jpg, photo-baz.jpg
     
     NOTE: Use "=" when suffixes start with "-" to avoid argument parsing issues.
     Provide enough unique suffixes for all slices; suffixes are never cycled.

  2. Template --suffix: use variables to generate names
     --suffix "{name}_{N}"           -> photo_1.jpg, photo_2.jpg
     
     Template variables:
       {name}  original filename (without extension)
       {row}   row index (from 0)
       {col}   column index (from 0)
       {n}     sequence number (from 0)
       {N}     sequence number (from 1)

  Output filenames must be unique across the batch, even with --force.
  Existing output files are overwritten only with --force; input images are never overwritten.
  Recursive processing excludes the output directory; input and output directories must differ.

Trim Sides:
  --trim-sides accepts combination of: t(top), b(bottom), l(left), r(right)
  
  Examples:
    --trim-sides tblr   trim all sides (default)
    --trim-sides lr     trim left and right only
    --trim-sides tb     trim top and bottom only
    --trim-sides lrb    trim left, right, and bottom (not top)

Examples:
  %(prog)s input.jpg output
  %(prog)s input.jpg output --force
  %(prog)s input.jpg output --suffixes="_a,_b,_c"
  %(prog)s input.jpg output --trim --trim-sides lr
  %(prog)s ./input ./output -R --trim --trim-sides lrb
  %(prog)s ./input ./output -R --suffixes="_a,_b,_c" -e webp -q 90
        '''
    )
    
    parser.add_argument('input', help='Input image file or directory')
    parser.add_argument('output', help='Output directory')
    
    # Directory options
    parser.add_argument('-R', '--recursive', action='store_true',
                        help='Recursively process subdirectories, preserving structure')
    
    # Separator detection
    parser.add_argument('-t', '--threshold', type=int, default=245,
                        help='White pixel threshold (0-255), default: 245')
    parser.add_argument('-s', '--min-size', type=int, default=50,
                        help='Minimum sub-image size in pixels, default: 50')
    parser.add_argument('-g', '--min-gap', type=int, default=3,
                        help='Minimum separator width in pixels, default: 3')
    parser.add_argument('-r', '--white-ratio', type=float, default=0.99,
                        help='White pixel ratio threshold for separator detection, default: 0.99')
    
    # Border trimming
    parser.add_argument('--trim', action='store_true',
                        help='Enable white border trimming')
    parser.add_argument('--trim-max', type=int, default=10,
                        help='Maximum pixels to trim per edge, default: 10')
    parser.add_argument('--trim-t', type=int, default=248,
                        help='Brightness threshold for trimming, default: 248')
    parser.add_argument('--trim-sides', type=str, default="tblr",
                        help='Sides to trim: t(top), b(bottom), l(left), r(right), default: tblr')
    
    # Output naming
    naming_group = parser.add_mutually_exclusive_group()
    naming_group.add_argument('--suffixes', type=str, default=None,
                              help='Comma-separated suffix list, e.g., --suffixes="_a,_b,_c"')
    naming_group.add_argument('--suffix', type=str, default="{name}_{row}_{col}",
                              help='Filename template, default: "{name}_{row}_{col}"')
    
    # Output format
    parser.add_argument('-e', '--format', type=str, default="webp",
                        choices=['jpg', 'png', 'webp'],
                        help='Output format: jpg, png, webp (default: webp)')
    parser.add_argument('-q', '--quality', type=int, default=95,
                        help='Output quality for jpg/webp (1-100), default: 95')
    parser.add_argument('-f', '--force', action='store_true',
                        help='Overwrite existing output files (batch filenames must still be unique)')
    
    args = parser.parse_args()
    
    # Validate trim-sides
    valid_sides = set('tblr')
    if not all(c in valid_sides for c in args.trim_sides.lower()):
        parser.error(f"--trim-sides must only contain t, b, l, r (got: {args.trim_sides})")
    
    suffix_list = parse_suffix_list(args.suffixes)
    
    common_args = {
        'white_threshold': args.threshold,
        'min_size': args.min_size,
        'min_gap': args.min_gap,
        'white_ratio': args.white_ratio,
        'trim': args.trim,
        'trim_max': args.trim_max,
        'trim_threshold': args.trim_t,
        'trim_sides': args.trim_sides,
        'suffix_template': args.suffix,
        'suffix_list': suffix_list,
        'output_format': args.format,
        'quality': args.quality,
        'force': args.force,
    }
    
    # Format trim sides for display
    sides_display = []
    if 't' in args.trim_sides.lower(): sides_display.append('top')
    if 'b' in args.trim_sides.lower(): sides_display.append('bottom')
    if 'l' in args.trim_sides.lower(): sides_display.append('left')
    if 'r' in args.trim_sides.lower(): sides_display.append('right')
    
    print("=" * 50)
    print("Composite Image Splitter")
    print("=" * 50)
    print(f"Input:  {args.input}")
    print(f"Output: {args.output}")
    print(f"Format: {args.format.upper()} (quality: {args.quality})")
    print(f"Recursive: {'Yes' if args.recursive else 'No'}")
    print(f"Overwrite: {'Yes' if args.force else 'No'}")
    if args.trim:
        print(f"Trim: {', '.join(sides_display)}")
    else:
        print(f"Trim: No")
    if suffix_list:
        print(f"Suffixes: {suffix_list}")
    else:
        print(f"Template: {args.suffix}")
    print("=" * 50 + "\n")
    
    try:
        if os.path.isfile(args.input):
            print(f"Processing: {args.input}")
            count = split_composite_image(args.input, args.output, **common_args)
            print(f"\nDone! Extracted {count} images -> {args.output}")

        elif os.path.isdir(args.input):
            total = process_directory(
                args.input,
                args.output,
                recursive=args.recursive,
                **common_args
            )
            print(f"\n{'='*50}")
            print(f"All done! Extracted {total} images -> {args.output}")
        else:
            raise FileNotFoundError(f"'{args.input}' not found")
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    
    return 0


if __name__ == "__main__":
    exit(main())
