import type { ComponentProps, CSSProperties } from 'react';
import Plot from 'react-plotly.js';
import { InspectablePlotlyFrame } from './PlotlyFigureTools';

export interface InspectablePlotProps extends ComponentProps<typeof Plot> {
    figureLabel: string;
    disableFigureTools?: boolean;
    hidePalette?: boolean;
    hideScales?: boolean;
    wrapperClassName?: string;
    wrapperStyle?: CSSProperties;
    plotWrapperClassName?: string;
    plotWrapperStyle?: CSSProperties;
}

/** Drop-in wrapper around react-plotly.js with the shared Figure Inspector and SVG/PNG/JSON export bar. */
export function InspectablePlot({
    figureLabel,
    data,
    layout,
    disableFigureTools = false,
    hidePalette = false,
    hideScales,
    wrapperClassName,
    wrapperStyle,
    plotWrapperClassName,
    plotWrapperStyle,
    ...plotProps
}: InspectablePlotProps) {
    return (
        <InspectablePlotlyFrame
            figureLabel={figureLabel}
            data={data}
            layout={layout}
            disableFigureTools={disableFigureTools}
            hidePalette={hidePalette}
            hideScales={hideScales}
            className={wrapperClassName}
            style={wrapperStyle}
        >
            {(applied) => {
                const plot = <Plot {...plotProps} data={applied.data} layout={applied.layout} />;
                if (plotWrapperClassName || plotWrapperStyle) {
                    return (
                        <div className={plotWrapperClassName} style={plotWrapperStyle}>
                            {plot}
                        </div>
                    );
                }
                return plot;
            }}
        </InspectablePlotlyFrame>
    );
}
