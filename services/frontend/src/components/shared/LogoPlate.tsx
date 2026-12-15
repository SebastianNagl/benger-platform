import Image from 'next/image'

interface LogoPlateProps {
  /** Name of the organisation; shown as text when there is no logo. */
  name: string
  /** Path of a local logo file. */
  logo?: string
  /** Alt text of the logo; empty when a visible name already labels it. */
  alt?: string
}

/**
 * A fixed-size white plate holding an organisation logo.
 *
 * Logos are made for a white ground (some are black wordmarks), so the plate
 * stays white in dark mode. Without a logo the name fills the same slot as
 * text, hidden from screen readers because the caller shows the name too.
 */
export function LogoPlate({ name, logo, alt = '' }: LogoPlateProps) {
  return (
    <div
      data-testid="logo-plate"
      className="flex h-16 w-52 max-w-full items-center justify-center rounded-md bg-white p-2"
    >
      {logo ? (
        // `fill` sizes the logo from the box: with fixed width and height
        // next/image warns whenever a narrow tile shrinks only the width.
        <div className="relative h-full w-full">
          <Image
            src={logo}
            alt={alt}
            fill
            sizes="192px"
            className="object-contain"
          />
        </div>
      ) : (
        <span
          aria-hidden="true"
          className="text-center text-sm leading-tight font-semibold text-zinc-900"
        >
          {name}
        </span>
      )}
    </div>
  )
}
